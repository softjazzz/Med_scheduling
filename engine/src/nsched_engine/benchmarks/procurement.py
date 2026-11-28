"""S28 (1C) procurement synthetic acceptance benchmarks & standardized observer.

Pure, de-identified library structures (no personal names, no phone numbers, no
tenant/DB dependencies) shared by engine tests, the standalone baseline CLI, and
API demo-seed services.
"""

from __future__ import annotations

import hashlib
import json
import platform
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from typing import Any, Literal

import ortools
import pydantic
from pydantic import Field

from nsched_engine.check import Roster, evaluate, evaluate_schedule
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.models import (
    MINUTES_PER_DAY,
    EngineModel,
    Ident,
    Segment,
    ShiftCode,
    Slot,
    State,
    StrSet,
)
from nsched_engine.solve import SolveOptions, solve

SourceKind = Literal[
    "hospital_frozen_baseline",
    "dev_synthetic_assumption",
    "pending_hospital_input",
]
ServiceLevel = Literal["ward", "department", "campus"]
StaffLevel = Literal["N0", "N1", "N2", "N3", "N4"]

EXPECTED_TIMING_POINT_KEYS: tuple[str, ...] = (
    "parse_and_validate_s",
    "model_compile_s",
    "first_feasible_wall_s",
    "solver_wall_s",
    "diagnose_wall_s",
    "independent_check_s",
    "end_to_end_wall_s",
)

# 30-nurse cross-month benchmark calendar anchors (S28-Q2)
WARD30_LEDGER_AS_OF = date(2026, 10, 13)
WARD30_HISTORY_START = date(2026, 10, 14)
WARD30_HISTORY_END = date(2026, 10, 27)
WARD30_HORIZON_START = date(2026, 10, 28)
WARD30_HORIZON_END = date(2026, 11, 3)

_WARD30_ROTATION_CYCLE: tuple[str, ...] = ("休", "N", "夜下", "休", "A", "A", "P")

_ENGINE_IMPLEMENTED_RULES: tuple[str, ...] = (
    "T01_one_primary_state",
    "T02_ward_coverage",
    "T03_eligibility",
    "T04_availability",
    "T05_min_rest_and_sequence",
    "T06_rolling_work_and_rest",
    "T10_fairness_with_ledgers",
    "route_a_oncall_slots_and_cross_midnight_overlap",
)

_DEFERRED_TO_SLICES: dict[str, str] = {
    "nursing_dept_locked_templates": "2A",
    "mentor_1_to_2_capacity": "2B",
    "exact_48h_night_gap": "2B",
    "cross_month_effective_night_dedup": "2B",
    "weekly_three_state_approval": "2C",
    "joint_cross_ward_solve": "3A",
    "department_total_floor": "3A",
    "two_week_split_approval": "3B",
}

_S30_ENGINE_IMPLEMENTED_RULES: tuple[str, ...] = (
    *_ENGINE_IMPLEMENTED_RULES,
    "T02_intern_coverage_exclusion",
    "T03_date_ranged_eligibility_and_oncall",
    "T05_exact_48h_night_interval",
    "T06_daily_work_minutes_cap",
    "T06_cross_month_effective_night_cap",
    "T08_mentor_1_to_2_capacity",
)

_S30_DEFERRED_TO_SLICES: dict[str, str] = {
    "weekly_three_state_approval": "2C",
    "joint_cross_ward_solve": "3A",
    "department_total_floor": "3A",
    "two_week_split_approval": "3B",
}

_S32_ENGINE_IMPLEMENTED_RULES: tuple[str, ...] = (
    *_S30_ENGINE_IMPLEMENTED_RULES,
    "multi_ward_joint_cross_ward_float",
    "T02_per_ward_and_dept_aggregate_coverage",
    "T08_same_ward_mentor_capacity",
    "T14_dept_balance_priority_tier",
)

_S32_DEFERRED_TO_SLICES: dict[str, str] = {
    "two_week_split_approval": "3B",
}

_S39_ENGINE_IMPLEMENTED_RULES: tuple[str, ...] = (
    *_S32_ENGINE_IMPLEMENTED_RULES,
    "T02_department_total_floor",
    "T03_pregnancy_restriction_window",
    "fortnight_split_weekly_publish",
)


class SourceTag(EngineModel):
    source_kind: SourceKind
    note: str = Field(min_length=1, max_length=300)


class ScenarioProvenance(EngineModel):
    overall_source: SourceKind
    prd_refs: tuple[str, ...] = Field(min_length=1)
    field_sources: dict[str, SourceTag] = Field(min_length=1)
    implemented_in_engine: tuple[str, ...] = _ENGINE_IMPLEMENTED_RULES
    deferred_to_slices: dict[str, str] = Field(default_factory=lambda: dict(_DEFERRED_TO_SLICES))


class ProcurementHorizon(EngineModel):
    start: date
    end: date
    approval_unit_days: int = Field(default=7, ge=1, le=31)


class WardSpec(EngineModel):
    code: Ident
    display_name: str = Field(min_length=1, max_length=64)
    staff_count: int = Field(ge=1)


class OrganizationTopology(EngineModel):
    campus_code: Ident
    department_code: Ident
    wards: tuple[WardSpec, ...] = Field(min_length=1)


class ProcurementShiftSpec(EngineModel):
    code: ShiftCode
    display_name: str = Field(min_length=1, max_length=32)
    slot: Slot = "primary"
    service_level: ServiceLevel = "ward"
    segments: tuple[Segment, ...] = ()
    paid_minutes: int = Field(default=0, ge=0, le=MINUTES_PER_DAY)
    is_night: bool = False
    state: State = "work"
    tags: StrSet = frozenset()
    counts_as_work_day: bool | None = None
    counts_as_rest_day: bool | None = None


class ProcurementStaffSpec(EngineModel):
    code: Ident
    level: StaffLevel
    home_ward: Ident
    floatable_wards: tuple[Ident, ...] = ()
    mentor_qualified: bool = False
    is_intern: bool = False
    pregnancy_restricted: bool = False
    independent_night_qualified: bool = True
    tier2_qualified: bool = False
    tier3_qualified: bool = False


class WardCoverageSpec(EngineModel):
    ward_code: Ident
    shift_code: ShiftCode
    min_staff: int = Field(ge=0)
    min_senior: int = Field(default=0, ge=0)
    slot: Slot = "primary"


class ProcurementMultiWardScenario(EngineModel):
    scenario_id: Ident
    title: str = Field(min_length=1, max_length=120)
    evaluation_only: bool = False
    horizon: ProcurementHorizon
    organization: OrganizationTopology
    shift_defs: tuple[ProcurementShiftSpec, ...] = Field(min_length=1)
    staff_pool: tuple[ProcurementStaffSpec, ...] = Field(min_length=1)
    ward_coverage: tuple[WardCoverageSpec, ...] = Field(min_length=1)
    department_total_floor: int | None = None
    provenance: ScenarioProvenance


@dataclass(frozen=True)
class ProcurementBenchmarkCase:
    scenario_id: str
    title: str
    evaluation_only: bool
    problem_payload: dict[str, Any]
    provenance: ScenarioProvenance
    witness_roster: Roster | None = None
    prior_month_effective_nights: dict[str, int] = field(default_factory=dict)
    expected_status: tuple[str, ...] = ("optimal", "feasible", "time_limit")
    source_multi_ward: ProcurementMultiWardScenario | None = None


def runtime_dependencies() -> dict[str, str]:
    return {
        "ortools": ortools.__version__,
        "pydantic": pydantic.__version__,
        "python": platform.python_version(),
    }


def _sha256_json(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def scenario_sha256(
    target: ProcurementBenchmarkCase | ProcurementMultiWardScenario | Mapping[str, Any],
) -> str:
    if isinstance(target, ProcurementMultiWardScenario):
        return _sha256_json(target.model_dump(mode="json"))
    if isinstance(target, ProcurementBenchmarkCase):
        doc: dict[str, Any] = {
            "scenario_id": target.scenario_id,
            "evaluation_only": target.evaluation_only,
            "provenance": target.provenance.model_dump(mode="json"),
            "prior_month_effective_nights": target.prior_month_effective_nights,
            "problem_payload": target.problem_payload,
        }
        if target.source_multi_ward is not None:
            doc["source_multi_ward"] = target.source_multi_ward.model_dump(mode="json")
        return _sha256_json(doc)
    return _sha256_json(dict(target))


def _date_span(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


# ---------------------------------------------------------------------------
# 30-nurse cross-month benchmark pure-data helpers & builders (AC-01 / AC-02)
# ---------------------------------------------------------------------------


def ward30_staff_specs() -> list[dict[str, Any]]:
    """30 de-identified staff: 2 fixed_admin + 28 rotating (7 phase groups x 4, 7 N3/N4)."""
    staff: list[dict[str, Any]] = [
        {"id": "W30-01", "labels": ["N2", "admin"], "pools": ["fixed_admin"]},
        {"id": "W30-02", "labels": ["N2", "admin"], "pools": ["fixed_admin"]},
    ]
    idx = 3
    for group in range(7):
        levels = (
            "N4" if group < 2 else "N3",
            "N2",
            "N1",
            "N1" if group < 4 else "N0",
        )
        for level in levels:
            labels = [level]
            if level in ("N3", "N4"):
                labels.append("senior")
            staff.append(
                {
                    "id": f"W30-{idx:02d}",
                    "labels": labels,
                    "pools": ["rotating"],
                }
            )
            idx += 1
    return staff


def ward30_shift_specs() -> list[dict[str, Any]]:
    """Engine-valid shift types for the 30-nurse cross-month benchmark."""
    return [
        {
            "code": "A",
            "display_name": "白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "P",
            "display_name": "小夜",
            "state": "work",
            "segments": [{"start": "16:00", "end": "00:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["evening"],
        },
        {
            "code": "N",
            "display_name": "大夜",
            "state": "work",
            "segments": [{"start": "00:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "办",
            "display_name": "行政白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["day", "admin"],
        },
        {
            "code": "夜下",
            "display_name": "夜下",
            "state": "rest",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["post_night"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
        {
            "code": "休",
            "display_name": "休息",
            "state": "rest",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["off"],
            "counts_as_work_day": False,
            "counts_as_rest_day": True,
        },
        {
            "code": "假",
            "display_name": "请假",
            "state": "leave",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["leave"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
    ]


def ward30_rule_entries() -> list[dict[str, Any]]:
    """Shared rule set for both feasible and conflict 30-nurse benchmarks."""
    return [
        {
            "id": "cov-A",
            "template": "T02",
            "priority": "hard",
            "business_label": "白班每日至少 8 人",
            "params": {"shifts": {"codes": ["A"]}, "min": 8},
        },
        {
            "id": "cov-P",
            "template": "T02",
            "priority": "hard",
            "business_label": "小夜每日至少 4 人",
            "params": {"shifts": {"codes": ["P"]}, "min": 4},
        },
        {
            "id": "cov-N",
            "template": "T02",
            "priority": "hard",
            "business_label": "大夜每日至少 4 人",
            "params": {"shifts": {"codes": ["N"]}, "min": 4},
        },
        {
            "id": "cov-N-senior",
            "template": "T02",
            "priority": "hard",
            "business_label": "大夜每日至少 1 名 N3 及以上",
            "params": {
                "staff": {"labels_any": ["N3", "N4"]},
                "shifts": {"codes": ["N"]},
                "min": 1,
            },
        },
        {
            "id": "cov-admin-weekday",
            "template": "T02",
            "priority": "hard",
            "business_label": "工作日行政白班至少 2 人",
            "params": {
                "staff": {"pools_any": ["fixed_admin"]},
                "shifts": {"codes": ["办"]},
                "dates": {"weekdays": [0, 1, 2, 3, 4]},
                "min": 2,
            },
        },
        {
            "id": "elig-admin-only",
            "template": "T03",
            "priority": "hard",
            "business_label": "行政白班池仅排行政白班或休假",
            "params": {
                "staff": {"pools_any": ["fixed_admin"]},
                "shifts": {"codes": ["办", "休", "假"]},
                "mode": "only",
            },
        },
        {
            "id": "elig-rotating-no-admin",
            "template": "T03",
            "priority": "hard",
            "business_label": "轮转池不排行政白班",
            "params": {
                "staff": {"pools_any": ["rotating"]},
                "shifts": {"codes": ["办"]},
                "mode": "deny",
            },
        },
        {
            "id": "min-rest-11h",
            "template": "T05",
            "priority": "hard",
            "business_label": "相邻班次至少间隔 11 小时",
            "params": {"kind": "min_rest", "min_rest_hours": 11},
        },
        {
            "id": "n-seq",
            "template": "T05",
            "priority": "hard",
            "business_label": "大夜后夜下再休息",
            "params": {
                "kind": "sequence",
                "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
            },
        },
        {
            "id": "post-night-only-after-n",
            "template": "T05",
            "priority": "hard",
            "business_label": "夜下只能排在大夜之后",
            "params": {
                "kind": "forbid",
                "from_shifts": {"codes": ["A", "P", "办", "夜下", "休", "假"]},
                "to_shifts": {"codes": ["夜下"]},
            },
        },
        {
            "id": "max-5-work",
            "template": "T06",
            "priority": "hard",
            "business_label": "任意连续 6 天最多工作 5 天",
            "params": {
                "basis": "work_days",
                "window": "rolling",
                "window_days": 6,
                "max": 5,
            },
        },
        {
            "id": "min-2-off",
            "template": "T06",
            "priority": "hard",
            "business_label": "任意连续 7 天至少休息 2 天",
            "params": {
                "basis": "rest_days",
                "window": "rolling",
                "window_days": 7,
                "min": 2,
            },
        },
        {
            "id": "fair-nights",
            "template": "T10",
            "priority": "normal",
            "weight": 5,
            "business_label": "轮转池大夜次数均衡",
            "params": {
                "staff": {"pools_any": ["rotating"]},
                "shifts": {"codes": ["N"]},
                "ledger_key": "nights",
                "max_spread": 1,
            },
        },
        {
            "id": "fair-weekends",
            "template": "T10",
            "priority": "low",
            "weight": 2,
            "business_label": "轮转池周末班次均衡",
            "params": {
                "staff": {"pools_any": ["rotating"]},
                "shifts": {"states": ["work"]},
                "dates": {"weekdays": [5, 6]},
                "max_spread": 2,
            },
        },
    ]


def _ward30_shift_for_day(staff_idx: int, day: date) -> str:
    """Deterministic 7-phase rotation spanning both 14d history and 7d horizon."""
    if staff_idx < 2:
        return "办" if day.weekday() < 5 else "休"
    group = (staff_idx - 2) // 4
    offset = (day - WARD30_HISTORY_START).days
    return _WARD30_ROTATION_CYCLE[(offset + group) % 7]


def ward30_history_cells() -> list[dict[str, Any]]:
    """14-day cross-month history.tail (2026-10-14..2026-10-27) for 30 staff."""
    staff = ward30_staff_specs()
    cells: list[dict[str, Any]] = []
    for day in _date_span(WARD30_HISTORY_START, WARD30_HISTORY_END):
        day_iso = day.isoformat()
        for idx, member in enumerate(staff):
            cells.append(
                {
                    "staff_id": member["id"],
                    "date": day_iso,
                    "shift_code": _ward30_shift_for_day(idx, day),
                }
            )
    return cells


def ward30_prior_month_effective_nights() -> dict[str, int]:
    """Effective published night counts in 2026-10-01..2026-10-13 for 2B reuse."""
    staff = ward30_staff_specs()
    counts: dict[str, int] = {}
    for idx, member in enumerate(staff):
        if idx < 2:
            counts[member["id"]] = 0
        else:
            group = (idx - 2) // 4
            counts[member["id"]] = 2 if group % 2 == 0 else 1
    return counts


def ward30_ledger_opening() -> dict[str, dict[str, int]]:
    """Opening ledger counts as of 2026-10-13."""
    prior = ward30_prior_month_effective_nights()
    nights: dict[str, int] = {}
    for idx, member in enumerate(ward30_staff_specs()):
        sid = member["id"]
        nights[sid] = 0 if idx < 2 else 10 + prior[sid]
    return {"nights": nights}


def ward30_witness_roster() -> Roster:
    """Deterministic non-solver feasible witness roster for 2026-10-28..2026-11-03."""
    staff = ward30_staff_specs()
    roster: Roster = {}
    for day in _date_span(WARD30_HORIZON_START, WARD30_HORIZON_END):
        for idx, member in enumerate(staff):
            roster[(member["id"], day)] = _ward30_shift_for_day(idx, day)
    return roster


def _ward30_provenance(*, conflict: bool) -> ScenarioProvenance:
    field_sources: dict[str, SourceTag] = {
        "horizon": SourceTag(
            source_kind="hospital_frozen_baseline",
            note="Cross-month week 2026-10-28..2026-11-03 with 14d tail per procurement review #2",
        ),
        "staff_pool": SourceTag(
            source_kind="dev_synthetic_assumption",
            note="30 de-identified nurses (2 fixed_admin + 28 rotating across 7 phase groups)",
        ),
        "shift_types": SourceTag(
            source_kind="dev_synthetic_assumption",
            note="Standard A/P/N/admin/post-night/off/leave shifts for 30-nurse general ward",
        ),
        "rules": SourceTag(
            source_kind="dev_synthetic_assumption",
            note="Shared coverage/rest/sequence/fairness rules with cov-N-senior(min=1)",
        ),
        "prior_month_effective_nights": SourceTag(
            source_kind="dev_synthetic_assumption",
            note="2026-10-01..2026-10-13 opening effective nights reserved for slice 2B dedup",
        ),
    }
    if conflict:
        field_sources["conflict_injection"] = SourceTag(
            source_kind="dev_synthetic_assumption",
            note="Approved leave (T04) on 2026-11-01 for all 7 N3/N4 staff vs cov-N-senior(min=1)",
        )
    return ScenarioProvenance(
        overall_source="dev_synthetic_assumption",
        prd_refs=("PRD-17.8",),
        field_sources=field_sources,
    )


def _ward30_base_payload() -> dict[str, Any]:
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": WARD30_HORIZON_START.isoformat(),
            "end": WARD30_HORIZON_END.isoformat(),
            "timezone": "Asia/Shanghai",
            "holidays": [],
        },
        "shift_types": ward30_shift_specs(),
        "staff": ward30_staff_specs(),
        "rules": ward30_rule_entries(),
        "fixed": [],
        "baseline": [],
        "history": {
            "tail": ward30_history_cells(),
            "ledgers": ward30_ledger_opening(),
        },
    }


def build_ward30_feasible_case() -> ProcurementBenchmarkCase:
    return ProcurementBenchmarkCase(
        scenario_id="ward30_cross_month_feasible",
        title="30-nurse general ward cross-month feasible benchmark (2026-10-28..11-03)",
        evaluation_only=False,
        problem_payload=_ward30_base_payload(),
        provenance=_ward30_provenance(conflict=False),
        witness_roster=ward30_witness_roster(),
        prior_month_effective_nights=ward30_prior_month_effective_nights(),
        expected_status=("optimal", "feasible", "time_limit"),
    )


def build_ward30_conflict_case() -> ProcurementBenchmarkCase:
    payload = _ward30_base_payload()
    payload["rules"] = [
        *payload["rules"],
        {
            "id": "leave-senior-2026-11-01",
            "template": "T04",
            "priority": "hard",
            "business_label": "高年资 2026-11-01 集中休假",
            "params": {
                "staff": {"labels_any": ["N3", "N4"]},
                "ranges": [{"start": "2026-11-01", "end": "2026-11-01"}],
                "kind": "leave",
            },
        },
    ]
    return ProcurementBenchmarkCase(
        scenario_id="ward30_cross_month_conflict",
        title="30-nurse general ward cross-month explainable hard-conflict benchmark",
        evaluation_only=False,
        problem_payload=payload,
        provenance=_ward30_provenance(conflict=True),
        witness_roster=None,
        prior_month_effective_nights=ward30_prior_month_effective_nights(),
        expected_status=("infeasible",),
    )


# ---------------------------------------------------------------------------
# 52-nurse ICU multi-ward scenario & ICU-A 26-nurse dev projection (AC-03)
# ---------------------------------------------------------------------------


def _icu_shift_defs() -> tuple[ProcurementShiftSpec, ...]:
    return (
        ProcurementShiftSpec(
            code="A",
            display_name="白班",
            slot="primary",
            service_level="ward",
            segments=(Segment(start=dt_time(8, 0), end=dt_time(16, 0), day_offset=0),),
            paid_minutes=480,
            is_night=False,
            state="work",
            tags=frozenset({"day"}),
        ),
        ProcurementShiftSpec(
            code="P",
            display_name="小夜",
            slot="primary",
            service_level="ward",
            segments=(Segment(start=dt_time(16, 0), end=dt_time(22, 0), day_offset=0),),
            paid_minutes=360,
            is_night=False,
            state="work",
            tags=frozenset({"evening"}),
        ),
        ProcurementShiftSpec(
            code="N",
            display_name="跨夜一值",
            slot="primary",
            service_level="ward",
            segments=(Segment(start=dt_time(22, 0), end=dt_time(8, 0), day_offset=0),),
            paid_minutes=600,
            is_night=True,
            state="work",
            tags=frozenset({"night"}),
        ),
        ProcurementShiftSpec(
            code="SB",
            display_name="病区备班",
            slot="standby",
            service_level="ward",
            segments=(Segment(start=dt_time(8, 0), end=dt_time(12, 0), day_offset=0),),
            paid_minutes=0,
            is_night=False,
            state="work",
            tags=frozenset({"standby"}),
            counts_as_work_day=False,
            counts_as_rest_day=False,
        ),
        ProcurementShiftSpec(
            code="T2",
            display_name="大科二值",
            slot="oncall_tier2",
            service_level="department",
            segments=(Segment(start=dt_time(18, 0), end=dt_time(8, 0), day_offset=0),),
            paid_minutes=0,
            is_night=True,
            state="work",
            tags=frozenset({"oncall_tier2"}),
            counts_as_work_day=False,
            counts_as_rest_day=False,
        ),
        ProcurementShiftSpec(
            code="T3",
            display_name="院区三值",
            slot="oncall_tier3",
            service_level="campus",
            segments=(Segment(start=dt_time(22, 0), end=dt_time(8, 0), day_offset=0),),
            paid_minutes=0,
            is_night=True,
            state="work",
            tags=frozenset({"oncall_tier3"}),
            counts_as_work_day=False,
            counts_as_rest_day=False,
        ),
        ProcurementShiftSpec(
            code="夜下",
            display_name="夜下",
            slot="primary",
            service_level="ward",
            segments=(),
            paid_minutes=0,
            is_night=False,
            state="rest",
            tags=frozenset({"post_night"}),
            counts_as_work_day=False,
            counts_as_rest_day=False,
        ),
        ProcurementShiftSpec(
            code="休",
            display_name="休息",
            slot="primary",
            service_level="ward",
            segments=(),
            paid_minutes=0,
            is_night=False,
            state="rest",
            tags=frozenset({"off"}),
            counts_as_work_day=False,
            counts_as_rest_day=True,
        ),
    )


def _build_icu_ward_staff(ward_code: str, peer_ward: str) -> list[ProcurementStaffSpec]:
    specs: list[ProcurementStaffSpec] = []
    # 26 nurses per ICU ward: 1 N4, 5 N3, 10 N2, 6 N1, 4 N0 (interns)
    level_counts: tuple[tuple[StaffLevel, int], ...] = (
        ("N4", 1),
        ("N3", 5),
        ("N2", 10),
        ("N1", 6),
        ("N0", 4),
    )
    levels: list[StaffLevel] = [lvl for lvl, count in level_counts for _ in range(count)]
    for idx, level in enumerate(levels, start=1):
        is_senior = level in ("N3", "N4")
        is_intern = level == "N0"
        pregnancy_restricted = level == "N1" and idx == 22
        independent_night = not is_intern and not pregnancy_restricted
        floatable = (peer_ward,) if (is_senior or (level == "N2" and idx <= 10)) else ()
        specs.append(
            ProcurementStaffSpec(
                code=f"{ward_code}-{idx:02d}",
                level=level,
                home_ward=ward_code,
                floatable_wards=floatable,
                mentor_qualified=is_senior or (level == "N2" and idx <= 10),
                is_intern=is_intern,
                pregnancy_restricted=pregnancy_restricted,
                independent_night_qualified=independent_night,
                tier2_qualified=is_senior or (level == "N2" and idx <= 10),
                tier3_qualified=is_senior and idx <= 2,
            )
        )
    return specs


def build_icu52_multi_ward_scenario() -> ProcurementMultiWardScenario:
    staff_pool = tuple(
        _build_icu_ward_staff("ICU-A", "ICU-B") + _build_icu_ward_staff("ICU-B", "ICU-A")
    )
    ward_coverage: list[WardCoverageSpec] = []
    for ward_code in ("ICU-A", "ICU-B"):
        ward_coverage.extend(
            [
                WardCoverageSpec(
                    ward_code=ward_code, shift_code="A", min_staff=6, min_senior=1, slot="primary"
                ),
                WardCoverageSpec(
                    ward_code=ward_code, shift_code="P", min_staff=3, min_senior=1, slot="primary"
                ),
                WardCoverageSpec(
                    ward_code=ward_code, shift_code="N", min_staff=3, min_senior=1, slot="primary"
                ),
                WardCoverageSpec(
                    ward_code=ward_code,
                    shift_code="SB",
                    min_staff=1,
                    min_senior=0,
                    slot="standby",
                ),
                WardCoverageSpec(
                    ward_code=ward_code,
                    shift_code="T2",
                    min_staff=1,
                    min_senior=1,
                    slot="oncall_tier2",
                ),
            ]
        )
    provenance = ScenarioProvenance(
        overall_source="dev_synthetic_assumption",
        prd_refs=("PRD-17.8", "PRD-17.9"),
        field_sources={
            "organization": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="Dual-ward ICU topology (ICU-A 26 + ICU-B 26 = 52) under DEPT-ICU",
            ),
            "shift_defs": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="Primary A/P/N (cross-midnight 22:00-08:00) plus standby/tier2/tier3 slots",
            ),
            "staff_pool": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="52 de-identified nurses with mentor/intern/night/tier2/tier3 flags",
            ),
            "ward_coverage": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="Per-ward daily minimums (A=6, P=3, N=3, SB=1, T2=1) with senior floors",
            ),
            "cross_ward_float_whitelist": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="Selected N2/N3/N4 nurses authorized to float between ICU-A and ICU-B",
            ),
            "department_total_floor": SourceTag(
                source_kind="pending_hospital_input",
                note="Department-wide minimum total headcount pending hospital confirmation",
            ),
            "timing_boundary": SourceTag(
                source_kind="pending_hospital_input",
                note="Hospital acceptance solve-time threshold pending real ward confirmation",
            ),
        },
    )
    return ProcurementMultiWardScenario(
        scenario_id="icu52_14d_multi_ward",
        title="52-nurse 14-day dual-ward ICU multi-ward benchmark (ICU-A 26 + ICU-B 26)",
        evaluation_only=False,
        horizon=ProcurementHorizon(
            start=date(2026, 11, 2),
            end=date(2026, 11, 15),
            approval_unit_days=7,
        ),
        organization=OrganizationTopology(
            campus_code="CAMPUS-MAIN",
            department_code="DEPT-ICU",
            wards=(
                WardSpec(code="ICU-A", display_name="重症医学科A区", staff_count=26),
                WardSpec(code="ICU-B", display_name="重症医学科B区", staff_count=26),
            ),
        ),
        shift_defs=_icu_shift_defs(),
        staff_pool=staff_pool,
        ward_coverage=tuple(ward_coverage),
        department_total_floor=None,
        provenance=provenance,
    )


def icu_a26_staff_specs() -> list[dict[str, Any]]:
    """Engine-valid staff list for the ICU-A 26-nurse single-ward projection."""
    icu = build_icu52_multi_ward_scenario()
    out: list[dict[str, Any]] = []
    for member in icu.staff_pool:
        if member.home_ward != "ICU-A":
            continue
        labels = [member.level]
        if member.level in ("N3", "N4"):
            labels.append("senior")
        if member.mentor_qualified:
            labels.append("mentor")
        if member.is_intern:
            labels.append("intern")
        if member.independent_night_qualified:
            labels.append("independent_night")
        else:
            labels.append("no_night")
        if member.tier2_qualified:
            labels.append("tier2_qualified")
        if member.tier3_qualified:
            labels.append("tier3_qualified")
        out.append({"id": member.code, "labels": labels, "pools": ["rotating", "ICU-A"]})
    return out


def icu_a26_shift_specs() -> list[dict[str, Any]]:
    """Engine-valid primary shifts for the ICU-A 26-nurse single-ward projection."""
    icu = build_icu52_multi_ward_scenario()
    shifts: list[dict[str, Any]] = []
    for spec in icu.shift_defs:
        if spec.slot != "primary":
            continue
        entry: dict[str, Any] = {
            "code": spec.code,
            "display_name": spec.display_name,
            "state": spec.state,
            "segments": [
                {
                    "start": seg.start.strftime("%H:%M"),
                    "end": seg.end.strftime("%H:%M"),
                    "day_offset": seg.day_offset,
                }
                for seg in spec.segments
            ],
            "paid_minutes": spec.paid_minutes,
            "tags": sorted(spec.tags),
        }
        if spec.counts_as_work_day is not None:
            entry["counts_as_work_day"] = spec.counts_as_work_day
        if spec.counts_as_rest_day is not None:
            entry["counts_as_rest_day"] = spec.counts_as_rest_day
        shifts.append(entry)
    shifts.append(
        {
            "code": "假",
            "display_name": "请假",
            "state": "leave",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["leave"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        }
    )
    return shifts


def icu_a26_rule_entries() -> list[dict[str, Any]]:
    """Engine-valid rules for the ICU-A 26-nurse 14-day single-ward projection."""
    return [
        {
            "id": "cov-A",
            "template": "T02",
            "priority": "hard",
            "business_label": "ICU-A 白班每日至少 6 人",
            "params": {"shifts": {"codes": ["A"]}, "min": 6},
        },
        {
            "id": "cov-P",
            "template": "T02",
            "priority": "hard",
            "business_label": "ICU-A 小夜每日至少 3 人",
            "params": {"shifts": {"codes": ["P"]}, "min": 3},
        },
        {
            "id": "cov-N",
            "template": "T02",
            "priority": "hard",
            "business_label": "ICU-A 跨夜一值每日至少 3 人",
            "params": {"shifts": {"codes": ["N"]}, "min": 3},
        },
        {
            "id": "cov-N-senior",
            "template": "T02",
            "priority": "hard",
            "business_label": "ICU-A 跨夜一值每日至少 1 名 N3 及以上",
            "params": {
                "staff": {"labels_any": ["N3", "N4"]},
                "shifts": {"codes": ["N"]},
                "min": 1,
            },
        },
        {
            "id": "elig-no-night",
            "template": "T03",
            "priority": "hard",
            "business_label": "无独立夜班资质人员不排跨夜一值",
            "params": {
                "staff": {"labels_any": ["no_night"]},
                "shifts": {"codes": ["N"]},
                "mode": "deny",
            },
        },
        {
            "id": "min-rest-11h",
            "template": "T05",
            "priority": "hard",
            "business_label": "相邻班次至少间隔 11 小时",
            "params": {"kind": "min_rest", "min_rest_hours": 11},
        },
        {
            "id": "n-seq",
            "template": "T05",
            "priority": "hard",
            "business_label": "跨夜一值后夜下再休息",
            "params": {
                "kind": "sequence",
                "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
            },
        },
        {
            "id": "post-night-only-after-n",
            "template": "T05",
            "priority": "hard",
            "business_label": "夜下只能排在跨夜一值之后",
            "params": {
                "kind": "forbid",
                "from_shifts": {"codes": ["A", "P", "夜下", "休", "假"]},
                "to_shifts": {"codes": ["夜下"]},
            },
        },
        {
            "id": "max-5-work",
            "template": "T06",
            "priority": "hard",
            "business_label": "任意连续 6 天最多工作 5 天",
            "params": {
                "basis": "work_days",
                "window": "rolling",
                "window_days": 6,
                "max": 5,
            },
        },
        {
            "id": "min-2-off",
            "template": "T06",
            "priority": "hard",
            "business_label": "任意连续 7 天至少休息 2 天",
            "params": {
                "basis": "rest_days",
                "window": "rolling",
                "window_days": 7,
                "min": 2,
            },
        },
        {
            "id": "fair-nights",
            "template": "T10",
            "priority": "normal",
            "weight": 5,
            "business_label": "可值夜班人员跨夜次数均衡",
            "params": {
                "staff": {"labels_any": ["independent_night"]},
                "shifts": {"codes": ["N"]},
                "max_spread": 2,
            },
        },
    ]


def build_icu52_dev_projection() -> ProcurementBenchmarkCase:
    icu = build_icu52_multi_ward_scenario()
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": icu.horizon.start.isoformat(),
            "end": icu.horizon.end.isoformat(),
            "timezone": "Asia/Shanghai",
            "holidays": [],
        },
        "shift_types": icu_a26_shift_specs(),
        "staff": icu_a26_staff_specs(),
        "rules": icu_a26_rule_entries(),
        "fixed": [],
        "baseline": [],
        "history": {"tail": [], "ledgers": {}},
    }
    return ProcurementBenchmarkCase(
        scenario_id="icu52_14d_dev_projection",
        title="ICU-A 26-nurse x 14-day single-ward engine projection from icu52_14d_multi_ward",
        evaluation_only=False,
        problem_payload=payload,
        provenance=icu.provenance,
        witness_roster=None,
        expected_status=("optimal", "feasible", "time_limit"),
        source_multi_ward=icu,
    )


def _icu52_s30_shift_specs(icu: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    shifts: list[dict[str, Any]] = []
    for spec in icu.shift_defs:
        entry: dict[str, Any] = {
            "code": spec.code,
            "display_name": spec.display_name,
            "state": spec.state,
            "slot": spec.slot,
            "segments": [
                {
                    "start": seg.start.strftime("%H:%M"),
                    "end": seg.end.strftime("%H:%M"),
                    "day_offset": seg.day_offset,
                }
                for seg in spec.segments
            ],
            "paid_minutes": spec.paid_minutes,
            "tags": sorted(spec.tags),
        }
        if spec.counts_as_work_day is not None:
            entry["counts_as_work_day"] = spec.counts_as_work_day
        if spec.counts_as_rest_day is not None:
            entry["counts_as_rest_day"] = spec.counts_as_rest_day
        shifts.append(entry)
    shifts.extend(
        [
            {
                "code": "假",
                "display_name": "请假",
                "state": "leave",
                "slot": "primary",
                "segments": [],
                "paid_minutes": 0,
                "tags": ["leave"],
                "counts_as_work_day": False,
                "counts_as_rest_day": False,
            },
            {
                "code": "ONCALL_ONLY",
                "display_name": "仅听班",
                "state": "oncall_only",
                "slot": "primary",
                "segments": [],
                "paid_minutes": 0,
                "tags": ["oncall_only"],
                "counts_as_work_day": False,
                "counts_as_rest_day": False,
            },
        ]
    )
    return shifts


def _icu52_s30_staff_specs(icu: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for member in icu.staff_pool:
        labels = [member.level]
        if member.level in ("N3", "N4"):
            labels.append("senior")
        if member.mentor_qualified:
            labels.append("mentor")
        if member.is_intern:
            labels.append("intern")
        if member.independent_night_qualified:
            labels.append("independent_night")
        else:
            labels.append("no_night")
        if member.tier2_qualified:
            labels.append("tier2_qualified")
        if member.tier3_qualified:
            labels.append("tier3_qualified")
        out.append(
            {
                "id": member.code,
                "labels": labels,
                "pools": ["rotating", member.home_ward],
                "counts_for_coverage": not member.is_intern,
            }
        )
    return out


def _icu52_s30_rule_entries(icu: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for ward in icu.organization.wards:
        w = ward.code
        rules.extend(
            [
                {
                    "id": f"cov-{w}-A",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 白班每日至少 6 名正式在岗",
                    "params": {
                        "staff": {"pools_any": [w]},
                        "shifts": {"codes": ["A"]},
                        "min": 6,
                    },
                },
                {
                    "id": f"cov-{w}-A-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 白班每日至少 1 名 N3 及以上",
                    "params": {
                        "staff": {"pools_any": [w], "labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["A"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-P",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 小夜每日至少 3 名正式在岗",
                    "params": {
                        "staff": {"pools_any": [w]},
                        "shifts": {"codes": ["P"]},
                        "min": 3,
                    },
                },
                {
                    "id": f"cov-{w}-P-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 小夜每日至少 1 名 N3 及以上",
                    "params": {
                        "staff": {"pools_any": [w], "labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["P"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-N",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 跨夜一值每日至少 3 名正式在岗",
                    "params": {
                        "staff": {"pools_any": [w]},
                        "shifts": {"codes": ["N"]},
                        "min": 3,
                    },
                },
                {
                    "id": f"cov-{w}-N-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 跨夜一值每日至少 1 名 N3 及以上",
                    "params": {
                        "staff": {"pools_any": [w], "labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["N"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-SB",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 病区备班每日至少 1 人",
                    "params": {
                        "staff": {"pools_any": [w]},
                        "shifts": {"codes": ["SB"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-T2",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 大科二值每日至少 1 名高年资",
                    "params": {
                        "staff": {"pools_any": [w], "labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["T2"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"gov-mentor-capacity-{w}",
                    "template": "T08",
                    "priority": "hard",
                    "business_label": f"{w} 带教容量 1 师同班最多带 2 名实习生",
                    "params": {
                        "mode": "mentor",
                        "staff_a": {"pools_any": [w], "labels_any": ["intern"]},
                        "staff_b": {"pools_any": [w], "labels_any": ["mentor"]},
                        "shifts": {"codes": ["A", "P"]},
                        "max_mentees_per_mentor": 2,
                    },
                },
            ]
        )

    restricted_ids = [m.code for m in icu.staff_pool if m.pregnancy_restricted]
    non_tier2_ids = [m.code for m in icu.staff_pool if not m.tier2_qualified]
    non_tier3_ids = [m.code for m in icu.staff_pool if not m.tier3_qualified]
    rules.extend(
        [
            {
                "id": "cov-campus-T3-weekend",
                "template": "T02",
                "priority": "hard",
                "business_label": "院区周末三值每日至少 1 人",
                "params": {
                    "staff": {"labels_any": ["tier3_qualified"]},
                    "shifts": {"codes": ["T3"]},
                    "dates": {"weekdays": [5, 6]},
                    "min": 1,
                },
            },
            {
                "id": "gov-independent-duty",
                "template": "T03",
                "priority": "hard",
                "business_label": "无独立值班资质人员禁排跨夜一值及二值三值",
                "params": {
                    "staff": {"labels_any": ["intern"]},
                    "shifts": {"codes": ["N", "T2", "T3"]},
                    "mode": "deny",
                },
            },
            {
                "id": "elig-tier2-qualified",
                "template": "T03",
                "priority": "hard",
                "business_label": "非二值资质人员禁排大科二值",
                "params": {
                    "staff": {"ids": non_tier2_ids},
                    "shifts": {"codes": ["T2"]},
                    "mode": "deny",
                },
            },
            {
                "id": "elig-tier3-qualified",
                "template": "T03",
                "priority": "hard",
                "business_label": "非三值资质人员禁排院区三值",
                "params": {
                    "staff": {"ids": non_tier3_ids},
                    "shifts": {"codes": ["T3"]},
                    "mode": "deny",
                },
            },
            {
                "id": "gov-restrict-window",
                "template": "T03",
                "priority": "hard",
                "business_label": "受限班次禁排",
                "params": {
                    "staff": {"ids": restricted_ids},
                    "shifts": {"codes": ["N", "T2"]},
                    "ranges": [{"start": "2026-11-04", "end": "2026-11-12"}],
                    "mode": "deny",
                },
            },
            {
                "id": "min-rest-11h",
                "template": "T05",
                "priority": "hard",
                "business_label": "相邻主班至少间隔 11 小时",
                "params": {"kind": "min_rest", "min_rest_hours": 11},
            },
            {
                "id": "gov-night-interval-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班之间至少间隔 48 小时",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N"]},
                    "min_interval_hours": 48,
                },
            },
            {
                "id": "n-seq",
                "template": "T05",
                "priority": "hard",
                "business_label": "跨夜一值后夜下再休息",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            },
            {
                "id": "post-night-only-after-n",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜下只能排在跨夜一值之后",
                "params": {
                    "kind": "forbid",
                    "from_shifts": {"codes": ["A", "P", "夜下", "休", "假", "ONCALL_ONLY"]},
                    "to_shifts": {"codes": ["夜下"]},
                },
            },
            {
                "id": "gov-daily-work-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "单日有效在岗工时不超过 720 分钟",
                "params": {
                    "basis": "minutes",
                    "window": "day",
                    "max": 720,
                },
            },
            {
                "id": "gov-monthly-night-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "自然月有效夜班不超过 8 次（含外部已发布夜班）",
                "params": {
                    "basis": "shifts",
                    "window": "month",
                    "shifts": {"codes": ["N"]},
                    "max": 8,
                    "include_external_published_nights": True,
                },
            },
            {
                "id": "max-5-work",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 6 天最多工作 5 天",
                "params": {
                    "basis": "work_days",
                    "window": "rolling",
                    "window_days": 6,
                    "max": 5,
                },
            },
            {
                "id": "min-2-off",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 7 天至少休息 2 天",
                "params": {
                    "basis": "rest_days",
                    "window": "rolling",
                    "window_days": 7,
                    "min": 2,
                },
            },
            {
                "id": "fair-nights",
                "template": "T10",
                "priority": "normal",
                "weight": 5,
                "business_label": "可值夜班人员跨夜次数均衡",
                "params": {
                    "staff": {"labels_any": ["independent_night"]},
                    "shifts": {"codes": ["N"]},
                    "max_spread": 2,
                },
            },
        ]
    )
    return rules


def _icu52_s30_external_nights() -> tuple[list[dict[str, Any]], list[str]]:
    night_seg = [{"start": "22:00", "end": "08:00", "day_offset": 0}]
    external: list[dict[str, Any]] = [
        # Pre-horizon published nights on 2026-11-01 (tests 48h interval across boundary + Nov cap)
        {
            "assignment_id": "ext-pub-20261101-icu-a-01",
            "staff_id": "ICU-A-01",
            "date": "2026-11-01",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-A",
            "source_period_id": "prev-week",
            "source_version": 1,
        },
        {
            "assignment_id": "ext-pub-20261101-icu-a-07",
            "staff_id": "ICU-A-07",
            "date": "2026-11-01",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-A",
            "source_period_id": "prev-week",
            "source_version": 1,
        },
        {
            "assignment_id": "ext-pub-20261101-icu-b-01",
            "staff_id": "ICU-B-01",
            "date": "2026-11-01",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-B",
            "source_period_id": "prev-week",
            "source_version": 1,
        },
        {
            "assignment_id": "ext-pub-20261101-icu-b-07",
            "staff_id": "ICU-B-07",
            "date": "2026-11-01",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-B",
            "source_period_id": "prev-week",
            "source_version": 1,
        },
        # Cross-month October published nights (should not consume November quota)
        {
            "assignment_id": "ext-pub-20261031-icu-a-02",
            "staff_id": "ICU-A-02",
            "date": "2026-10-31",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-A",
            "source_period_id": "prev-week",
            "source_version": 1,
        },
        {
            "assignment_id": "ext-pub-20261031-icu-b-02",
            "staff_id": "ICU-B-02",
            "date": "2026-10-31",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-B",
            "source_period_id": "prev-week",
            "source_version": 1,
        },
        # Replaced published nights from current period (deduplicated via replaced_assignment_ids)
        {
            "assignment_id": "ext-replaced-20261102-icu-a-03",
            "staff_id": "ICU-A-03",
            "date": "2026-11-02",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-A",
            "source_period_id": "curr-period-v1",
            "source_version": 1,
        },
        {
            "assignment_id": "ext-replaced-20261102-icu-b-03",
            "staff_id": "ICU-B-03",
            "date": "2026-11-02",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "ICU-B",
            "source_period_id": "curr-period-v1",
            "source_version": 1,
        },
    ]
    replaced = [
        "ext-replaced-20261102-icu-a-03",
        "ext-replaced-20261102-icu-b-03",
    ]
    return external, replaced


def build_icu52_s30_scale_fixture() -> ProcurementBenchmarkCase:
    """52-nurse x 14-day synthetic dev fixture exercising all S30 (2B) constraints."""
    icu = build_icu52_multi_ward_scenario()
    external_nights, replaced_ids = _icu52_s30_external_nights()
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "enforce_segment_overlap": True,
        "horizon": {
            "start": icu.horizon.start.isoformat(),
            "end": icu.horizon.end.isoformat(),
            "timezone": "Asia/Shanghai",
            "holidays": [],
        },
        "shift_types": _icu52_s30_shift_specs(icu),
        "staff": _icu52_s30_staff_specs(icu),
        "rules": _icu52_s30_rule_entries(icu),
        "fixed": [],
        "baseline": [],
        "history": {
            "tail": [],
            "ledgers": {},
            "external_published_nights": external_nights,
            "replaced_assignment_ids": replaced_ids,
        },
    }
    provenance = ScenarioProvenance(
        overall_source="dev_synthetic_assumption",
        prd_refs=("PRD-17.1", "PRD-17.2", "PRD-17.3", "PRD-17.4", "PRD-17.8", "PRD-17.9"),
        field_sources={
            "organization": SourceTag(
                source_kind="dev_synthetic_assumption",
                note=(
                    "Synthetic dev fixture: 52 nurses (ICU-A 26 + ICU-B 26) x 14 days, "
                    "per-ward pools"
                ),
            ),
            "s30_2b_constraints": SourceTag(
                source_kind="dev_synthetic_assumption",
                note=(
                    "Full S30 2B rule set: timeline overlap, Route A oncall, intern coverage "
                    "exclusion, T08 mentor 1:2 capacity, date-ranged T03, daily 720m cap, "
                    "48h night interval, and natural-month external night cap with dedup"
                ),
            ),
            "joint_cross_ward_solve": SourceTag(
                source_kind="pending_hospital_input",
                note="Cross-ward floating and joint multi-ward optimization deferred to slice 3A",
            ),
            "department_total_floor": SourceTag(
                source_kind="pending_hospital_input",
                note="Department-wide minimum headcount floor deferred to slice 3A",
            ),
            "timing_boundary": SourceTag(
                source_kind="pending_hospital_input",
                note="Synthetic dev scale observation only; not hospital acceptance sign-off",
            ),
        },
        implemented_in_engine=_S30_ENGINE_IMPLEMENTED_RULES,
        deferred_to_slices=dict(_S30_DEFERRED_TO_SLICES),
    )
    return ProcurementBenchmarkCase(
        scenario_id="icu52_14d_s30_scale_fixture",
        title=(
            "52-nurse x 14-day ICU full-S30 (2B) synthetic dev scale fixture "
            "(ICU-A 26 + ICU-B 26, per-ward pools)"
        ),
        evaluation_only=False,
        problem_payload=payload,
        provenance=provenance,
        witness_roster=None,
        expected_status=("optimal", "feasible", "time_limit"),
        source_multi_ward=icu,
    )


# ---------------------------------------------------------------------------
# 80-nurse 4-ward surgery research probe (AC-03, evaluation_only=True)
# ---------------------------------------------------------------------------


def build_surgery80_multi_ward_scenario() -> ProcurementMultiWardScenario:
    ward_codes = ("SURG-1", "SURG-2", "SURG-3", "SURG-4")
    wards = tuple(
        WardSpec(code=code, display_name=f"外科大科{idx}病区", staff_count=20)
        for idx, code in enumerate(ward_codes, start=1)
    )
    staff_pool: list[ProcurementStaffSpec] = []
    ward_coverage: list[WardCoverageSpec] = []
    # 20 nurses per ward: 1 N4, 4 N3, 7 N2, 5 N1, 3 N0
    per_ward_counts: tuple[tuple[StaffLevel, int], ...] = (
        ("N4", 1),
        ("N3", 4),
        ("N2", 7),
        ("N1", 5),
        ("N0", 3),
    )
    per_ward_levels: list[StaffLevel] = [
        lvl for lvl, count in per_ward_counts for _ in range(count)
    ]
    for w_idx, ward_code in enumerate(ward_codes):
        peer = ward_codes[(w_idx + 1) % len(ward_codes)]
        for s_idx, level in enumerate(per_ward_levels, start=1):
            is_senior = level in ("N3", "N4")
            is_intern = level == "N0"
            staff_pool.append(
                ProcurementStaffSpec(
                    code=f"{ward_code}-{s_idx:02d}",
                    level=level,
                    home_ward=ward_code,
                    floatable_wards=(peer,) if is_senior or (level == "N2" and s_idx <= 8) else (),
                    mentor_qualified=is_senior,
                    is_intern=is_intern,
                    pregnancy_restricted=False,
                    independent_night_qualified=not is_intern,
                    tier2_qualified=is_senior,
                    tier3_qualified=level == "N4",
                )
            )
        ward_coverage.extend(
            [
                WardCoverageSpec(
                    ward_code=ward_code, shift_code="A", min_staff=5, min_senior=1, slot="primary"
                ),
                WardCoverageSpec(
                    ward_code=ward_code, shift_code="P", min_staff=2, min_senior=0, slot="primary"
                ),
                WardCoverageSpec(
                    ward_code=ward_code, shift_code="N", min_staff=2, min_senior=1, slot="primary"
                ),
                WardCoverageSpec(
                    ward_code=ward_code,
                    shift_code="SB",
                    min_staff=1,
                    min_senior=0,
                    slot="standby",
                ),
            ]
        )

    provenance = ScenarioProvenance(
        overall_source="dev_synthetic_assumption",
        prd_refs=("PRD-17.8", "PRD-17.9"),
        field_sources={
            "organization": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="4 surgical wards x 20 nurses = 80 nurses research scale probe",
            ),
            "shift_defs": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="Shared primary + standby/tier2/tier3 shift structure with cross-midnight N",
            ),
            "staff_pool": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="80 de-identified nurses across 4 wards",
            ),
            "ward_coverage": SourceTag(
                source_kind="dev_synthetic_assumption",
                note="Per-ward daily minimums (A=5, P=2, N=2, SB=1) for research probe",
            ),
            "department_total_floor": SourceTag(
                source_kind="pending_hospital_input",
                note="Department-level floor pending hospital input",
            ),
            "timing_boundary": SourceTag(
                source_kind="pending_hospital_input",
                note=(
                    "Evaluation-only probe; no hard 120s acceptance gate "
                    "until hospital rules freeze"
                ),
            ),
        },
    )
    return ProcurementMultiWardScenario(
        scenario_id="surgery80_4ward_probe",
        title="80-nurse 14-day 4-ward surgery department research scale probe (evaluation_only)",
        evaluation_only=True,
        horizon=ProcurementHorizon(
            start=date(2026, 11, 2),
            end=date(2026, 11, 15),
            approval_unit_days=7,
        ),
        organization=OrganizationTopology(
            campus_code="CAMPUS-MAIN",
            department_code="DEPT-SURGERY",
            wards=wards,
        ),
        shift_defs=_icu_shift_defs(),
        staff_pool=tuple(staff_pool),
        ward_coverage=tuple(ward_coverage),
        department_total_floor=None,
        provenance=provenance,
    )


def build_surgery80_probe_case() -> ProcurementBenchmarkCase:
    surg = build_surgery80_multi_ward_scenario()
    staff_entries: list[dict[str, Any]] = []
    for member in surg.staff_pool:
        labels = [member.level]
        if member.level in ("N3", "N4"):
            labels.append("senior")
        if member.independent_night_qualified:
            labels.append("independent_night")
        else:
            labels.append("no_night")
        staff_entries.append(
            {
                "id": member.code,
                "labels": labels,
                "pools": [member.home_ward, "rotating"],
            }
        )

    rules: list[dict[str, Any]] = []
    for ward in surg.organization.wards:
        rules.extend(
            [
                {
                    "id": f"cov-{ward.code}-A",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{ward.code} 白班至少 5 人",
                    "params": {
                        "staff": {"pools_any": [ward.code]},
                        "shifts": {"codes": ["A"]},
                        "min": 5,
                    },
                },
                {
                    "id": f"cov-{ward.code}-P",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{ward.code} 小夜至少 2 人",
                    "params": {
                        "staff": {"pools_any": [ward.code]},
                        "shifts": {"codes": ["P"]},
                        "min": 2,
                    },
                },
                {
                    "id": f"cov-{ward.code}-N",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{ward.code} 夜班至少 2 人",
                    "params": {
                        "staff": {"pools_any": [ward.code]},
                        "shifts": {"codes": ["N"]},
                        "min": 2,
                    },
                },
                {
                    "id": f"cov-{ward.code}-N-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{ward.code} 夜班至少 1 名 N3 及以上",
                    "params": {
                        "staff": {"pools_any": [ward.code], "labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["N"]},
                        "min": 1,
                    },
                },
            ]
        )
    rules.extend(
        [
            {
                "id": "elig-no-night",
                "template": "T03",
                "priority": "hard",
                "business_label": "实习生不排跨夜一值",
                "params": {
                    "staff": {"labels_any": ["no_night"]},
                    "shifts": {"codes": ["N"]},
                    "mode": "deny",
                },
            },
            {
                "id": "min-rest-11h",
                "template": "T05",
                "priority": "hard",
                "business_label": "相邻班次至少间隔 11 小时",
                "params": {"kind": "min_rest", "min_rest_hours": 11},
            },
            {
                "id": "n-seq",
                "template": "T05",
                "priority": "hard",
                "business_label": "跨夜一值后夜下再休息",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            },
            {
                "id": "max-5-work",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 6 天最多工作 5 天",
                "params": {
                    "basis": "work_days",
                    "window": "rolling",
                    "window_days": 6,
                    "max": 5,
                },
            },
            {
                "id": "min-2-off",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 7 天至少休息 2 天",
                "params": {
                    "basis": "rest_days",
                    "window": "rolling",
                    "window_days": 7,
                    "min": 2,
                },
            },
        ]
    )

    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": surg.horizon.start.isoformat(),
            "end": surg.horizon.end.isoformat(),
            "timezone": "Asia/Shanghai",
            "holidays": [],
        },
        "shift_types": icu_a26_shift_specs(),
        "staff": staff_entries,
        "rules": rules,
        "fixed": [],
        "baseline": [],
        "history": {"tail": [], "ledgers": {}},
    }
    return ProcurementBenchmarkCase(
        scenario_id="surgery80_4ward_probe",
        title="80-nurse 14-day 4-ward surgery probe (evaluation_only)",
        evaluation_only=True,
        problem_payload=payload,
        provenance=surg.provenance,
        witness_roster=None,
        expected_status=("optimal", "feasible", "time_limit", "unknown"),
        source_multi_ward=surg,
    )


# ---------------------------------------------------------------------------
# Standardized 7-point timing observer (AC-04, S28-Q5)
# ---------------------------------------------------------------------------


def _round_opt(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def observe_benchmark_case(
    case: ProcurementBenchmarkCase,
    options: SolveOptions | None = None,
) -> dict[str, Any]:
    """Run one benchmark case and record standardized 7-point timings & fingerprints."""
    solve_opts = replace(options or SolveOptions(), capture_trace=True)
    e2e_started = time.perf_counter()

    parse_started = time.perf_counter()
    parsed = parse_problem(case.problem_payload)
    parse_and_validate_s = time.perf_counter() - parse_started
    if not parsed.ok or parsed.problem is None:
        raise ValueError(f"benchmark case {case.scenario_id} failed validation: {parsed.issues}")

    problem = parsed.problem
    problem_fp = fingerprint(problem)
    case_sha = scenario_sha256(case)

    witness_hard_violations: int | None = None
    if case.witness_roster is not None:
        witness_hard_violations = len(evaluate(problem, case.witness_roster).violations)

    result = solve(problem, solve_opts)

    independent_hard_violations: int | None = None
    independent_check_s = 0.0
    if result.roster is not None:
        check_started = time.perf_counter()
        independent_eval = evaluate_schedule(
            problem,
            result.roster,
            oncall_assignments=result.oncall_assignments,
        )
        independent_check_s = time.perf_counter() - check_started
        independent_hard_violations = len(independent_eval.violations)

    end_to_end_wall_s = time.perf_counter() - e2e_started

    first_feasible_wall_s: float | None = None
    template_deltas: list[dict[str, Any]] = []
    if result.trace is not None:
        if result.trace.solver_calls:
            first_call = result.trace.solver_calls[0]
            if first_call.phase == "feasibility":
                first_feasible_wall_s = first_call.first_solution_wall_time_s
        if result.trace.model_samples:
            template_deltas = [
                {
                    "template": delta.template,
                    "model_variables_total": delta.model_variables_total,
                    "model_boolean_variables": delta.model_boolean_variables,
                    "model_integer_variables": delta.model_integer_variables,
                    "model_constraints_total": delta.model_constraints_total,
                }
                for delta in result.trace.model_samples[0].template_deltas
            ]

    diagnosis = result.diagnosis
    diagnosis_summary = diagnosis.summary if diagnosis is not None else None
    diagnosis_gap_count = len(diagnosis.gaps) if diagnosis is not None else 0
    diagnosis_conflict_verified = (
        bool(diagnosis.conflict.verified)
        if diagnosis is not None and diagnosis.conflict is not None
        else None
    )

    return {
        "scenario_id": case.scenario_id,
        "title": case.title,
        "evaluation_only": case.evaluation_only,
        "dependencies": runtime_dependencies(),
        "scenario_sha256": case_sha,
        "problem_fingerprint": problem_fp,
        "staff_count": len(problem.staff),
        "horizon_days": (problem.horizon.end - problem.horizon.start).days + 1,
        "provenance": case.provenance.model_dump(mode="json"),
        "implemented_in_engine": list(case.provenance.implemented_in_engine),
        "deferred_to_slices": dict(case.provenance.deferred_to_slices),
        "timing_points_s": {
            "parse_and_validate_s": round(parse_and_validate_s, 6),
            "model_compile_s": round(float(result.stats.get("build_time_s", 0.0)), 6),
            "first_feasible_wall_s": _round_opt(first_feasible_wall_s),
            "solver_wall_s": round(float(result.stats.get("solver_wall_time_s", 0.0)), 6),
            "diagnose_wall_s": round(float(result.stats.get("diagnosis_wall_time_s", 0.0)), 6),
            "independent_check_s": round(independent_check_s, 6),
            "end_to_end_wall_s": round(end_to_end_wall_s, 6),
        },
        "model_size": {
            "assignment_variables": int(result.stats.get("assignment_variables", 0)),
            "oncall_variables": int(result.stats.get("oncall_variables", 0)),
            "model_variables_total": int(result.stats.get("model_variables_total", 0)),
            "model_boolean_variables": int(result.stats.get("model_boolean_variables", 0)),
            "model_integer_variables": int(result.stats.get("model_integer_variables", 0)),
            "model_constraints_total": int(result.stats.get("model_constraints_total", 0)),
            "template_deltas": template_deltas,
        },
        "status": result.status,
        "publishable": result.publishable,
        "independent_hard_violations": independent_hard_violations,
        "witness_hard_violations": witness_hard_violations,
        "diagnosis_summary": diagnosis_summary,
        "diagnosis_gap_count": diagnosis_gap_count,
        "diagnosis_conflict_verified": diagnosis_conflict_verified,
    }


# ---------------------------------------------------------------------------
# S32 (3A) 52-nurse ICU (26+26) multi-ward joint solve fixture & observer (AC-08)
# ---------------------------------------------------------------------------


def _icu52_s32_staff_specs(icu: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for member in icu.staff_pool:
        labels = [member.level]
        if member.level in ("N3", "N4"):
            labels.append("senior")
        if member.mentor_qualified:
            labels.append("mentor")
        if member.is_intern:
            labels.append("intern")
        if member.independent_night_qualified:
            labels.append("independent_night")
        else:
            labels.append("no_night")
        if member.tier2_qualified:
            labels.append("tier2_qualified")
        if member.tier3_qualified:
            labels.append("tier3_qualified")
        out.append(
            {
                "id": member.code,
                "labels": labels,
                "pools": ["rotating", member.home_ward],
                "counts_for_coverage": not member.is_intern,
                "home_ward_id": member.home_ward,
                "support_ward_ids": list(member.floatable_wards),
            }
        )
    return out


def _icu52_s32_rule_entries(icu: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for ward in icu.organization.wards:
        w = ward.code
        rules.extend(
            [
                {
                    "id": f"cov-{w}-A",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 白班每日至少 6 名正式在岗",
                    "params": {"ward_id": w, "shifts": {"codes": ["A"]}, "min": 6},
                },
                {
                    "id": f"cov-{w}-A-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 白班每日至少 1 名 N3 及以上",
                    "params": {
                        "ward_id": w,
                        "staff": {"labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["A"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-P",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 小夜每日至少 3 名正式在岗",
                    "params": {"ward_id": w, "shifts": {"codes": ["P"]}, "min": 3},
                },
                {
                    "id": f"cov-{w}-P-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 小夜每日至少 1 名 N3 及以上",
                    "params": {
                        "ward_id": w,
                        "staff": {"labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["P"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-N",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 跨夜一值每日至少 3 名正式在岗",
                    "params": {"ward_id": w, "shifts": {"codes": ["N"]}, "min": 3},
                },
                {
                    "id": f"cov-{w}-N-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 跨夜一值每日至少 1 名 N3 及以上",
                    "params": {
                        "ward_id": w,
                        "staff": {"labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["N"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-SB",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 病区备班每日至少 1 人",
                    "params": {"ward_id": w, "shifts": {"codes": ["SB"]}, "min": 1},
                },
                {
                    "id": f"cov-{w}-T2",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 大科二值每日至少 1 名高年资",
                    "params": {
                        "ward_id": w,
                        "staff": {"labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["T2"]},
                        "min": 1,
                    },
                },
            ]
        )

    restricted_ids = [m.code for m in icu.staff_pool if m.pregnancy_restricted]
    non_tier2_ids = [m.code for m in icu.staff_pool if not m.tier2_qualified]
    non_tier3_ids = [m.code for m in icu.staff_pool if not m.tier3_qualified]
    rules.extend(
        [
            {
                "id": "gov-mentor-capacity-joint",
                "template": "T08",
                "priority": "hard",
                "business_label": "同病区带教容量 1 师同班最多带 2 名实习生",
                "params": {
                    "mode": "mentor",
                    "staff_a": {"labels_any": ["intern"]},
                    "staff_b": {"labels_any": ["mentor"]},
                    "shifts": {"codes": ["A", "P"]},
                    "max_mentees_per_mentor": 2,
                },
            },
            {
                "id": "cov-campus-T3-weekend",
                "template": "T02",
                "priority": "hard",
                "business_label": "院区周末三值每日至少 1 人",
                "params": {
                    "staff": {"labels_any": ["tier3_qualified"]},
                    "shifts": {"codes": ["T3"]},
                    "dates": {"weekdays": [5, 6]},
                    "min": 1,
                },
            },
            {
                "id": "gov-independent-duty",
                "template": "T03",
                "priority": "hard",
                "business_label": "无独立值班资质人员禁排跨夜一值及二值三值",
                "params": {
                    "staff": {"labels_any": ["intern"]},
                    "shifts": {"codes": ["N", "T2", "T3"]},
                    "mode": "deny",
                },
            },
            {
                "id": "elig-tier2-qualified",
                "template": "T03",
                "priority": "hard",
                "business_label": "非二值资质人员禁排大科二值",
                "params": {
                    "staff": {"ids": non_tier2_ids},
                    "shifts": {"codes": ["T2"]},
                    "mode": "deny",
                },
            },
            {
                "id": "elig-tier3-qualified",
                "template": "T03",
                "priority": "hard",
                "business_label": "非三值资质人员禁排院区三值",
                "params": {
                    "staff": {"ids": non_tier3_ids},
                    "shifts": {"codes": ["T3"]},
                    "mode": "deny",
                },
            },
            {
                "id": "gov-restrict-window",
                "template": "T03",
                "priority": "hard",
                "business_label": "受限班次禁排",
                "params": {
                    "staff": {"ids": restricted_ids},
                    "shifts": {"codes": ["N", "T2"]},
                    "ranges": [{"start": "2026-11-04", "end": "2026-11-12"}],
                    "mode": "deny",
                },
            },
            {
                "id": "min-rest-11h",
                "template": "T05",
                "priority": "hard",
                "business_label": "相邻主班至少间隔 11 小时",
                "params": {"kind": "min_rest", "min_rest_hours": 11},
            },
            {
                "id": "gov-night-interval-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班之间至少间隔 48 小时",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N"]},
                    "min_interval_hours": 48,
                },
            },
            {
                "id": "n-seq",
                "template": "T05",
                "priority": "hard",
                "business_label": "跨夜一值后夜下再休息",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            },
            {
                "id": "post-night-only-after-n",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜下只能排在跨夜一值之后",
                "params": {
                    "kind": "forbid",
                    "from_shifts": {"codes": ["A", "P", "夜下", "休", "假", "ONCALL_ONLY"]},
                    "to_shifts": {"codes": ["夜下"]},
                },
            },
            {
                "id": "gov-daily-work-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "单日有效在岗工时不超过 720 分钟",
                "params": {"basis": "minutes", "window": "day", "max": 720},
            },
            {
                "id": "gov-monthly-night-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "自然月有效夜班不超过 8 次（含外部已发布夜班）",
                "params": {
                    "basis": "shifts",
                    "window": "month",
                    "shifts": {"codes": ["N"]},
                    "max": 8,
                    "include_external_published_nights": True,
                },
            },
            {
                "id": "max-5-work",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 6 天最多工作 5 天",
                "params": {
                    "basis": "work_days",
                    "window": "rolling",
                    "window_days": 6,
                    "max": 5,
                },
            },
            {
                "id": "min-2-off",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 7 天至少休息 2 天",
                "params": {
                    "basis": "rest_days",
                    "window": "rolling",
                    "window_days": 7,
                    "min": 2,
                },
            },
            {
                "id": "dept-load-balance",
                "template": "T14",
                "priority": "dept_balance",
                "weight": 1,
                "business_label": "ICU 大科跨病区负荷均衡",
                "params": {
                    "shifts": {"codes": ["A", "P", "N"]},
                    "max_spread": 0,
                },
            },
            {
                "id": "fair-nights",
                "template": "T10",
                "priority": "normal",
                "weight": 5,
                "business_label": "可值夜班人员跨夜次数均衡",
                "params": {
                    "staff": {"labels_any": ["independent_night"]},
                    "shifts": {"codes": ["N"]},
                    "max_spread": 2,
                },
            },
        ]
    )
    return rules


def build_icu52_joint_problem() -> ProcurementBenchmarkCase:
    """52-nurse (26+26) x 14-day synthetic dev multi-ward joint solve fixture (S32 AC-08)."""
    icu = build_icu52_multi_ward_scenario()
    external_nights, replaced_ids = _icu52_s30_external_nights()
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "enforce_segment_overlap": True,
        "horizon": {
            "start": icu.horizon.start.isoformat(),
            "end": icu.horizon.end.isoformat(),
            "timezone": "Asia/Shanghai",
            "holidays": [],
        },
        "wards": [{"id": w.code, "display_name": w.display_name} for w in icu.organization.wards],
        "shift_types": _icu52_s30_shift_specs(icu),
        "staff": _icu52_s32_staff_specs(icu),
        "rules": _icu52_s32_rule_entries(icu),
        "fixed": [],
        "baseline": [],
        "history": {
            "tail": [],
            "ledgers": {},
            "external_published_nights": external_nights,
            "replaced_assignment_ids": replaced_ids,
        },
    }
    provenance = ScenarioProvenance(
        overall_source="dev_synthetic_assumption",
        prd_refs=("PRD-17.4", "PRD-17.5", "PRD-17.8", "PRD-17.9"),
        field_sources={
            "organization": SourceTag(
                source_kind="dev_synthetic_assumption",
                note=(
                    "Synthetic dev fixture: 52 nurses (ICU-A 26 + ICU-B 26) x 14 days, "
                    "multi-ward joint solve with cross-ward support whitelist"
                ),
            ),
            "s32_joint_rules": SourceTag(
                source_kind="dev_synthetic_assumption",
                note=(
                    "Per-ward T02 coverage, T14 dept_balance priority tier, same-ward T08 "
                    "mentor 1:2 capacity, 48h night interval, Route A oncall, external nights"
                ),
            ),
            "timing_boundary": SourceTag(
                source_kind="pending_hospital_input",
                note="Synthetic dev fixture observation only; not real hospital acceptance data",
            ),
        },
        implemented_in_engine=_S32_ENGINE_IMPLEMENTED_RULES,
        deferred_to_slices=dict(_S32_DEFERRED_TO_SLICES),
    )
    return ProcurementBenchmarkCase(
        scenario_id="icu52_14d_joint_multi_ward",
        title=(
            "52-nurse (26+26) x 14-day ICU multi-ward joint solve synthetic dev fixture "
            "(ICU-A + ICU-B with T14 dept_balance)"
        ),
        evaluation_only=False,
        problem_payload=payload,
        provenance=provenance,
        witness_roster=None,
        expected_status=("optimal", "feasible", "time_limit"),
        source_multi_ward=icu,
    )


def observe_icu52_joint(options: SolveOptions | None = None) -> dict[str, Any]:
    """Run serial ICU 52-nurse (26+26) joint solve observation with independent verification."""
    case = build_icu52_joint_problem()
    solve_opts = replace(
        options or SolveOptions(workers=8, seed=0, time_limit_s=30.0),
        capture_trace=True,
    )
    e2e_started = time.perf_counter()

    parse_started = time.perf_counter()
    parsed = parse_problem(case.problem_payload)
    parse_and_validate_s = time.perf_counter() - parse_started
    if not parsed.ok or parsed.problem is None:
        raise ValueError(f"ICU52 joint fixture failed validation: {parsed.issues}")

    problem = parsed.problem
    problem_fp = fingerprint(problem)
    case_sha = scenario_sha256(case)

    result = solve(problem, solve_opts)

    independent_hard_violations: int | None = None
    independent_check_s = 0.0
    dept_balance_measure: int | None = None
    dept_balance_breach_count = 0
    coverage_aggregate_consistent = False
    cross_ward_support_shifts = 0
    ward_coverage_summary: dict[str, Any] = {}

    if result.roster is not None:
        check_started = time.perf_counter()
        ev = evaluate_schedule(
            problem,
            result.roster,
            oncall_assignments=result.oncall_assignments,
            ward_assignments=result.ward_assignments,
        )
        independent_check_s = time.perf_counter() - check_started
        independent_hard_violations = len(ev.violations)
        dept_balance_measure = ev.measures.get("dept-load-balance")
        dept_balance_breach_count = len(ev.breaches.get("dept-load-balance", ()))

        # Verify per-ward coverage sum == department aggregate coverage on every day
        work_codes = frozenset(
            s.code for s in problem.shift_types if s.slot == "primary" and s.state == "work"
        )
        all_days = _date_span(problem.horizon.start, problem.horizon.end)
        consistent = True
        for day in all_days:
            day_iso = day.isoformat()
            per_ward_sum = sum(
                int(result.ward_summaries[w.id]["daily_coverage"][day_iso])
                for w in problem.model.wards
            )
            dept_total = sum(
                1
                for s in problem.staff
                if s.counts_for_coverage and result.roster[(s.id, day)] in work_codes
            )
            if per_ward_sum != dept_total:
                consistent = False
                break
        coverage_aggregate_consistent = consistent
        cross_ward_support_shifts = sum(
            int(summary["float_in_count"]) for summary in result.ward_summaries.values()
        )
        for ward_id, summary in result.ward_summaries.items():
            daily_vals = list(summary["daily_coverage"].values())
            ward_coverage_summary[ward_id] = {
                "display_name": summary["display_name"],
                "min_daily_coverage": min(daily_vals) if daily_vals else 0,
                "max_daily_coverage": max(daily_vals) if daily_vals else 0,
                "total_coverage_shifts": summary["total_coverage_shifts"],
                "float_in_count": summary["float_in_count"],
                "float_out_count": summary["float_out_count"],
                "daily_coverage": summary["daily_coverage"],
            }

    end_to_end_wall_s = time.perf_counter() - e2e_started

    first_feasible_wall_s: float | None = None
    template_deltas: list[dict[str, Any]] = []
    if result.trace is not None:
        if result.trace.solver_calls:
            first_call = result.trace.solver_calls[0]
            if first_call.phase == "feasibility":
                first_feasible_wall_s = first_call.first_solution_wall_time_s
        if result.trace.model_samples:
            template_deltas = [
                {
                    "template": delta.template,
                    "model_variables_total": delta.model_variables_total,
                    "model_boolean_variables": delta.model_boolean_variables,
                    "model_integer_variables": delta.model_integer_variables,
                    "model_constraints_total": delta.model_constraints_total,
                }
                for delta in result.trace.model_samples[0].template_deltas
            ]

    return {
        "schema_version": "s32-icu52-joint-observation/v1",
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "source_kind": "dev_synthetic_assumption",
        "synthetic_dev_fixture": True,
        "data_source_note": (
            "合成开发夹具（dev_synthetic_assumption），仅用于 S32 3A ICU 52 人（26+26）"
            "多病区联合求解规模与均衡观测，非真实医院验收数据。"
        ),
        "scenario_id": case.scenario_id,
        "title": case.title,
        "dependencies": runtime_dependencies(),
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor(),
        },
        "solver_options": {
            "workers": solve_opts.workers,
            "seed": solve_opts.seed,
            "time_limit_s": solve_opts.time_limit_s,
        },
        "scenario_sha256": case_sha,
        "problem_fingerprint": problem_fp,
        "staff_count": len(problem.staff),
        "horizon_days": (problem.horizon.end - problem.horizon.start).days + 1,
        "wards": [{"id": w.id, "display_name": w.display_name} for w in problem.model.wards],
        "timing_points_s": {
            "parse_and_validate_s": round(parse_and_validate_s, 6),
            "model_compile_s": round(float(result.stats.get("build_time_s", 0.0)), 6),
            "first_feasible_wall_s": _round_opt(first_feasible_wall_s),
            "solver_wall_s": round(float(result.stats.get("solver_wall_time_s", 0.0)), 6),
            "diagnose_wall_s": round(float(result.stats.get("diagnosis_wall_time_s", 0.0)), 6),
            "independent_check_s": round(independent_check_s, 6),
            "end_to_end_wall_s": round(end_to_end_wall_s, 6),
        },
        "model_size": {
            "assignment_variables": int(result.stats.get("assignment_variables", 0)),
            "oncall_variables": int(result.stats.get("oncall_variables", 0)),
            "model_variables_total": int(result.stats.get("model_variables_total", 0)),
            "model_boolean_variables": int(result.stats.get("model_boolean_variables", 0)),
            "model_integer_variables": int(result.stats.get("model_integer_variables", 0)),
            "model_constraints_total": int(result.stats.get("model_constraints_total", 0)),
            "template_deltas": template_deltas,
        },
        "status": result.status,
        "publishable": result.publishable,
        "independent_hard_violations": independent_hard_violations,
        "coverage_aggregate_consistent": coverage_aggregate_consistent,
        "cross_ward_support_shifts": cross_ward_support_shifts,
        "dept_balance_measure": dept_balance_measure,
        "dept_balance_breach_count": dept_balance_breach_count,
        "stages": [
            {
                "tier": s.tier,
                "objective": s.objective,
                "bound": s.bound,
                "optimal": s.optimal,
                "seconds": round(s.seconds, 6),
            }
            for s in result.stages
        ],
        "ward_coverage_summary": ward_coverage_summary,
    }


# ---------------------------------------------------------------------------
# S39 (Stage 5) 80-nurse 4-ward surgical department joint solve benchmark
# ---------------------------------------------------------------------------

_S39_PREGNANCY_RESTRICTED_IDS: tuple[str, ...] = (
    "SURG-1-06",
    "SURG-2-06",
    "SURG-3-06",
    "SURG-4-06",
)
_S39_DEPT_TOTAL_FLOOR = 38


def _surgical80_s39_staff_specs(surg: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    restricted_set = frozenset(_S39_PREGNANCY_RESTRICTED_IDS)
    out: list[dict[str, Any]] = []
    for member in surg.staff_pool:
        is_pregnant = member.code in restricted_set
        labels = [member.level]
        if member.level in ("N3", "N4"):
            labels.append("senior")
        if member.mentor_qualified:
            labels.append("mentor")
        if member.is_intern:
            labels.append("intern")
        if is_pregnant:
            labels.append("pregnancy_restricted")
        if member.independent_night_qualified and not is_pregnant:
            labels.append("independent_night")
        else:
            labels.append("no_night")
        if member.tier2_qualified:
            labels.append("tier2_qualified")
        if member.tier3_qualified:
            labels.append("tier3_qualified")
        out.append(
            {
                "id": member.code,
                "labels": labels,
                "pools": ["rotating", member.home_ward],
                "counts_for_coverage": not member.is_intern,
                "home_ward_id": member.home_ward,
                "support_ward_ids": list(member.floatable_wards),
            }
        )
    return out


def _surgical80_s39_external_nights() -> tuple[list[dict[str, Any]], list[str]]:
    night_seg = [{"start": "22:00", "end": "08:00", "day_offset": 0}]
    external: list[dict[str, Any]] = [
        {
            "assignment_id": f"ext-pub-20261101-surg-{idx}-01",
            "staff_id": f"SURG-{idx}-01",
            "date": "2026-11-01",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": f"SURG-{idx}",
            "source_period_id": "prev-week",
            "source_version": 1,
        }
        for idx in range(1, 5)
    ]
    # Cross-month October published night (must not consume November monthly quota)
    external.append(
        {
            "assignment_id": "ext-pub-20261031-surg-1-02",
            "staff_id": "SURG-1-02",
            "date": "2026-10-31",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "SURG-1",
            "source_period_id": "prev-week",
            "source_version": 1,
        }
    )
    # Replaced published night from current period (deduplicated via replaced_assignment_ids)
    external.append(
        {
            "assignment_id": "ext-replaced-20261102-surg-1-03",
            "staff_id": "SURG-1-03",
            "date": "2026-11-02",
            "shift_code": "N",
            "slot": "primary",
            "segments": night_seg,
            "source_ward_id": "SURG-1",
            "source_period_id": "curr-period-v1",
            "source_version": 1,
        }
    )
    return external, ["ext-replaced-20261102-surg-1-03"]


def _surgical80_s39_rule_entries(surg: ProcurementMultiWardScenario) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for ward in surg.organization.wards:
        w = ward.code
        rules.extend(
            [
                {
                    "id": f"cov-{w}-A",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 白班每日至少 5 名正式在岗",
                    "params": {"ward_id": w, "shifts": {"codes": ["A"]}, "min": 5},
                },
                {
                    "id": f"cov-{w}-A-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 白班每日至少 1 名 N3 及以上",
                    "params": {
                        "ward_id": w,
                        "staff": {"labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["A"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-P",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 小夜每日至少 2 名正式在岗",
                    "params": {"ward_id": w, "shifts": {"codes": ["P"]}, "min": 2},
                },
                {
                    "id": f"cov-{w}-N",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 跨夜一值每日至少 2 名正式在岗",
                    "params": {"ward_id": w, "shifts": {"codes": ["N"]}, "min": 2},
                },
                {
                    "id": f"cov-{w}-N-senior",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 跨夜一值每日至少 1 名 N3 及以上",
                    "params": {
                        "ward_id": w,
                        "staff": {"labels_any": ["N3", "N4"]},
                        "shifts": {"codes": ["N"]},
                        "min": 1,
                    },
                },
                {
                    "id": f"cov-{w}-SB",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{w} 病区备班每日至少 1 人",
                    "params": {"ward_id": w, "shifts": {"codes": ["SB"]}, "min": 1},
                },
            ]
        )

    non_tier2_ids = [m.code for m in surg.staff_pool if not m.tier2_qualified]
    non_tier3_ids = [m.code for m in surg.staff_pool if not m.tier3_qualified]
    rules.extend(
        [
            {
                "id": "cov-dept-total-floor",
                "template": "T02",
                "priority": "hard",
                "business_label": f"外科大科每日正式在岗主班总量至少 {_S39_DEPT_TOTAL_FLOOR} 人",
                "params": {
                    "shifts": {"codes": ["A", "P", "N"]},
                    "min": _S39_DEPT_TOTAL_FLOOR,
                },
            },
            {
                "id": "cov-dept-T2",
                "template": "T02",
                "priority": "hard",
                "business_label": "外科大科二值每日至少 1 名高年资",
                "params": {
                    "staff": {"labels_any": ["N3", "N4"]},
                    "shifts": {"codes": ["T2"]},
                    "min": 1,
                },
            },
            {
                "id": "gov-mentor-capacity-joint",
                "template": "T08",
                "priority": "hard",
                "business_label": "同病区带教容量 1 师同班最多带 2 名实习生",
                "params": {
                    "mode": "mentor",
                    "staff_a": {"labels_any": ["intern"]},
                    "staff_b": {"labels_any": ["mentor"]},
                    "shifts": {"codes": ["A", "P"]},
                    "max_mentees_per_mentor": 2,
                },
            },
            {
                "id": "gov-independent-duty",
                "template": "T03",
                "priority": "hard",
                "business_label": "实习生禁排跨夜一值及二值三值",
                "params": {
                    "staff": {"labels_any": ["intern"]},
                    "shifts": {"codes": ["N", "T2", "T3"]},
                    "mode": "deny",
                },
            },
            {
                "id": "elig-tier2-qualified",
                "template": "T03",
                "priority": "hard",
                "business_label": "非二值资质人员禁排大科二值",
                "params": {
                    "staff": {"ids": non_tier2_ids},
                    "shifts": {"codes": ["T2"]},
                    "mode": "deny",
                },
            },
            {
                "id": "elig-tier3-qualified",
                "template": "T03",
                "priority": "hard",
                "business_label": "非三值资质人员禁排院区三值",
                "params": {
                    "staff": {"ids": non_tier3_ids},
                    "shifts": {"codes": ["T3"]},
                    "mode": "deny",
                },
            },
            {
                "id": "gov-pregnancy-restrict-window",
                "template": "T03",
                "priority": "hard",
                "business_label": "孕哺受限区间禁排跨夜一值与大科二值",
                "params": {
                    "staff": {"ids": list(_S39_PREGNANCY_RESTRICTED_IDS)},
                    "shifts": {"codes": ["N", "T2"]},
                    "ranges": [
                        {
                            "start": surg.horizon.start.isoformat(),
                            "end": surg.horizon.end.isoformat(),
                        }
                    ],
                    "mode": "deny",
                },
            },
            {
                "id": "min-rest-11h",
                "template": "T05",
                "priority": "hard",
                "business_label": "相邻主班至少间隔 11 小时",
                "params": {"kind": "min_rest", "min_rest_hours": 11},
            },
            {
                "id": "gov-night-interval-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班之间至少间隔 48 小时",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N"]},
                    "min_interval_hours": 48,
                },
            },
            {
                "id": "n-seq",
                "template": "T05",
                "priority": "hard",
                "business_label": "跨夜一值后夜下再休息",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            },
            {
                "id": "post-night-only-after-n",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜下只能排在跨夜一值之后",
                "params": {
                    "kind": "forbid",
                    "from_shifts": {"codes": ["A", "P", "夜下", "休", "假", "ONCALL_ONLY"]},
                    "to_shifts": {"codes": ["夜下"]},
                },
            },
            {
                "id": "gov-daily-work-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "单日有效在岗工时不超过 720 分钟",
                "params": {"basis": "minutes", "window": "day", "max": 720},
            },
            {
                "id": "gov-monthly-night-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "自然月有效夜班不超过 8 次（含外部已发布夜班）",
                "params": {
                    "basis": "shifts",
                    "window": "month",
                    "shifts": {"codes": ["N"]},
                    "max": 8,
                    "include_external_published_nights": True,
                },
            },
            {
                "id": "max-5-work",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 6 天最多工作 5 天",
                "params": {
                    "basis": "work_days",
                    "window": "rolling",
                    "window_days": 6,
                    "max": 5,
                },
            },
            {
                "id": "min-2-off",
                "template": "T06",
                "priority": "hard",
                "business_label": "任意连续 7 天至少休息 2 天",
                "params": {
                    "basis": "rest_days",
                    "window": "rolling",
                    "window_days": 7,
                    "min": 2,
                },
            },
            {
                "id": "dept-load-balance",
                "template": "T14",
                "priority": "dept_balance",
                "weight": 1,
                "business_label": "外科大科跨病区负荷均衡",
                "params": {
                    "shifts": {"codes": ["A", "P", "N"]},
                    "max_spread": 1,
                },
            },
            {
                "id": "fair-nights",
                "template": "T10",
                "priority": "normal",
                "weight": 5,
                "business_label": "可值夜班人员跨夜次数均衡",
                "params": {
                    "staff": {"labels_any": ["independent_night"]},
                    "shifts": {"codes": ["N"]},
                    "max_spread": 2,
                },
            },
        ]
    )
    return rules


def build_surgical80_s39_joint_problem() -> ProcurementBenchmarkCase:
    """80-nurse (4 x 20) x 14-day surgical department joint solve synthetic dev benchmark (S39)."""
    surg = build_surgery80_multi_ward_scenario()
    external_nights, replaced_ids = _surgical80_s39_external_nights()
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "enforce_segment_overlap": True,
        "horizon": {
            "start": surg.horizon.start.isoformat(),
            "end": surg.horizon.end.isoformat(),
            "timezone": "Asia/Shanghai",
            "holidays": [],
        },
        "wards": [{"id": w.code, "display_name": w.display_name} for w in surg.organization.wards],
        "shift_types": _icu52_s30_shift_specs(surg),
        "staff": _surgical80_s39_staff_specs(surg),
        "rules": _surgical80_s39_rule_entries(surg),
        "fixed": [],
        "baseline": [],
        "history": {
            "tail": [],
            "ledgers": {},
            "external_published_nights": external_nights,
            "replaced_assignment_ids": replaced_ids,
        },
    }
    provenance = ScenarioProvenance(
        overall_source="dev_synthetic_assumption",
        prd_refs=("PRD-17.4", "PRD-17.5", "PRD-17.8", "PRD-17.9"),
        field_sources={
            "organization": SourceTag(
                source_kind="dev_synthetic_assumption",
                note=(
                    "Synthetic dev benchmark: 80 nurses across 4 surgical wards "
                    "(SURG-1..4, 20 per ward) x 14 days under DEPT-SURGERY"
                ),
            ),
            "s39_shared_constraints": SourceTag(
                source_kind="dev_synthetic_assumption",
                note=(
                    "Per-ward T02 + dept total floor (>=38), T14 dept_balance, same-ward T08 "
                    "1:2 mentor capacity with intern coverage exclusion, pregnancy T03 window, "
                    "48h night interval, monthly <=8 nights with external dedup, daily <=720m cap"
                ),
            ),
            "hospital_formal_input": SourceTag(
                source_kind="pending_hospital_input",
                note=(
                    "Real hospital surgical ward roster, staffing floors, and contractual "
                    "timing start/stop definitions remain pending PRD 17.9 hospital input"
                ),
            ),
        },
        implemented_in_engine=_S39_ENGINE_IMPLEMENTED_RULES,
        deferred_to_slices={},
    )
    return ProcurementBenchmarkCase(
        scenario_id="surgical80_4wards_14d_s39_joint",
        title=(
            "80-nurse (4x20) x 14-day surgical department multi-ward joint solve "
            "synthetic dev benchmark (S39)"
        ),
        evaluation_only=False,
        problem_payload=payload,
        provenance=provenance,
        witness_roster=None,
        expected_status=("optimal", "feasible", "time_limit"),
        source_multi_ward=surg,
    )


def observe_surgical80_4wards(options: SolveOptions | None = None) -> dict[str, Any]:
    """Run serial 80-nurse 4-ward surgical joint solve observation with independent verification."""
    case = build_surgical80_s39_joint_problem()
    solve_opts = replace(
        options or SolveOptions(workers=8, seed=0, time_limit_s=120.0),
        capture_trace=True,
    )
    e2e_started = time.perf_counter()

    parse_started = time.perf_counter()
    parsed = parse_problem(case.problem_payload)
    parse_and_validate_s = time.perf_counter() - parse_started
    if not parsed.ok or parsed.problem is None:
        raise ValueError(f"S39 surgical80 joint fixture failed validation: {parsed.issues}")

    problem = parsed.problem
    problem_fp = fingerprint(problem)
    case_sha = scenario_sha256(case)

    result = solve(problem, solve_opts)

    independent_hard_violations: int | None = None
    independent_check_s = 0.0
    dept_balance_measure: int | None = None
    dept_balance_breach_count = 0
    coverage_aggregate_consistent = False
    min_department_daily_coverage = 0
    pregnancy_restricted_night_or_t2_count: int | None = None
    cross_ward_support_shifts = 0
    ward_coverage_summary: dict[str, Any] = {}
    verified_shared_constraints: dict[str, bool] = {
        "night_interval_48h": False,
        "monthly_night_cap_8_with_external_dedup": False,
        "daily_work_minutes_cap_720": False,
        "dept_min_headcount_floor": False,
        "mentor_1_to_2_and_intern_excluded": False,
        "pregnancy_restriction_window": False,
    }

    if result.roster is not None:
        check_started = time.perf_counter()
        ev = evaluate_schedule(
            problem,
            result.roster,
            oncall_assignments=result.oncall_assignments,
            ward_assignments=result.ward_assignments,
        )
        independent_check_s = time.perf_counter() - check_started
        independent_hard_violations = len(ev.violations)
        dept_balance_measure = ev.measures.get("dept-load-balance")
        dept_balance_breach_count = len(ev.breaches.get("dept-load-balance", ()))

        work_codes = frozenset(
            s.code for s in problem.shift_types if s.slot == "primary" and s.state == "work"
        )
        all_days = _date_span(problem.horizon.start, problem.horizon.end)
        consistent = True
        dept_daily_totals: list[int] = []
        for day in all_days:
            day_iso = day.isoformat()
            per_ward_sum = sum(
                int(result.ward_summaries[w.id]["daily_coverage"][day_iso])
                for w in problem.model.wards
            )
            dept_total = sum(
                1
                for s in problem.staff
                if s.counts_for_coverage and result.roster[(s.id, day)] in work_codes
            )
            dept_daily_totals.append(dept_total)
            if per_ward_sum != dept_total:
                consistent = False
        coverage_aggregate_consistent = consistent
        min_department_daily_coverage = min(dept_daily_totals) if dept_daily_totals else 0

        restricted_set = frozenset(_S39_PREGNANCY_RESTRICTED_IDS)
        preg_primary_n = sum(
            1 for sid in restricted_set for day in all_days if result.roster.get((sid, day)) == "N"
        )
        preg_oncall_t2 = sum(
            1
            for item in result.oncall_assignments
            if item.staff_id in restricted_set and item.shift_code == "T2"
        )
        pregnancy_restricted_night_or_t2_count = preg_primary_n + preg_oncall_t2

        rule_ids = {r.id for r in problem.rules}
        violated_rule_ids = {v.rule_id for v in ev.violations}
        intern_staff = [s for s in problem.staff if "intern" in s.labels]
        verified_shared_constraints = {
            "night_interval_48h": (
                "gov-night-interval-48h" in rule_ids
                and "gov-night-interval-48h" not in violated_rule_ids
            ),
            "monthly_night_cap_8_with_external_dedup": (
                "gov-monthly-night-max" in rule_ids
                and "gov-monthly-night-max" not in violated_rule_ids
                and bool(problem.model.history.external_published_nights)
                and bool(problem.model.history.replaced_assignment_ids)
            ),
            "daily_work_minutes_cap_720": (
                "gov-daily-work-max" in rule_ids and "gov-daily-work-max" not in violated_rule_ids
            ),
            "dept_min_headcount_floor": (
                "cov-dept-total-floor" in rule_ids
                and "cov-dept-total-floor" not in violated_rule_ids
                and coverage_aggregate_consistent
                and min_department_daily_coverage >= _S39_DEPT_TOTAL_FLOOR
            ),
            "mentor_1_to_2_and_intern_excluded": (
                "gov-mentor-capacity-joint" in rule_ids
                and "gov-mentor-capacity-joint" not in violated_rule_ids
                and len(intern_staff) == 12
                and all(not s.counts_for_coverage for s in intern_staff)
            ),
            "pregnancy_restriction_window": (
                "gov-pregnancy-restrict-window" in rule_ids
                and "gov-pregnancy-restrict-window" not in violated_rule_ids
                and pregnancy_restricted_night_or_t2_count == 0
            ),
        }

        cross_ward_support_shifts = sum(
            int(summary["float_in_count"]) for summary in result.ward_summaries.values()
        )
        for ward_id, summary in result.ward_summaries.items():
            daily_vals = list(summary["daily_coverage"].values())
            ward_coverage_summary[ward_id] = {
                "display_name": summary["display_name"],
                "min_daily_coverage": min(daily_vals) if daily_vals else 0,
                "max_daily_coverage": max(daily_vals) if daily_vals else 0,
                "total_coverage_shifts": summary["total_coverage_shifts"],
                "float_in_count": summary["float_in_count"],
                "float_out_count": summary["float_out_count"],
                "daily_coverage": summary["daily_coverage"],
            }

    end_to_end_wall_s = time.perf_counter() - e2e_started

    first_feasible_wall_s: float | None = None
    template_deltas: list[dict[str, Any]] = []
    if result.trace is not None:
        if result.trace.solver_calls:
            first_call = result.trace.solver_calls[0]
            if first_call.phase == "feasibility":
                first_feasible_wall_s = first_call.first_solution_wall_time_s
        if result.trace.model_samples:
            template_deltas = [
                {
                    "template": delta.template,
                    "model_variables_total": delta.model_variables_total,
                    "model_boolean_variables": delta.model_boolean_variables,
                    "model_integer_variables": delta.model_integer_variables,
                    "model_constraints_total": delta.model_constraints_total,
                }
                for delta in result.trace.model_samples[0].template_deltas
            ]

    return {
        "schema_version": "s39-surgical80-4wards-observation/v1",
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "source": "synthetic_dev_benchmark",
        "source_kind": "dev_synthetic_assumption",
        "synthetic_dev_fixture": True,
        "hospital_formal_acceptance": False,
        "wall_clock_budget_s": 120.0,
        "within_120s_budget": end_to_end_wall_s <= 120.0,
        "data_source_note": (
            "合成研发基准（synthetic_dev_benchmark / dev_synthetic_assumption），"
            "复用 S28 外科 80 人 4 病区（SURG-1..4）× 14 天拓扑，仅用于阶段五专项性能与约束验证，"
            "非 PRD §17.9 院方追加正式输入或合同签字数据。"
        ),
        "timing_boundary_note": (
            "7 点计时起止边界：parse_and_validate_s 起于 parse_problem(payload)，"
            "依次记录模型编译 model_compile_s、首可行解 first_feasible_wall_s、求解器墙钟 "
            "solver_wall_s、诊断 diagnose_wall_s、独立校验 independent_check_s，至独立校验结束的"
            "总墙钟 end_to_end_wall_s（预算 <= 120.0s）；"
            "院方正式合同计时起止点仍以 PRD §17.9 确认口径为准。"
        ),
        "scenario_id": case.scenario_id,
        "title": case.title,
        "dependencies": runtime_dependencies(),
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor(),
        },
        "solver_options": {
            "workers": solve_opts.workers,
            "seed": solve_opts.seed,
            "time_limit_s": solve_opts.time_limit_s,
        },
        "scenario_sha256": case_sha,
        "problem_fingerprint": problem_fp,
        "staff_count": len(problem.staff),
        "horizon_days": (problem.horizon.end - problem.horizon.start).days + 1,
        "wards": [{"id": w.id, "display_name": w.display_name} for w in problem.model.wards],
        "department_total_floor": _S39_DEPT_TOTAL_FLOOR,
        "min_department_daily_coverage": min_department_daily_coverage,
        "pregnancy_restricted_night_or_t2_count": pregnancy_restricted_night_or_t2_count,
        "verified_shared_constraints": verified_shared_constraints,
        "timing_points_s": {
            "parse_and_validate_s": round(parse_and_validate_s, 6),
            "model_compile_s": round(float(result.stats.get("build_time_s", 0.0)), 6),
            "first_feasible_wall_s": _round_opt(first_feasible_wall_s),
            "solver_wall_s": round(float(result.stats.get("solver_wall_time_s", 0.0)), 6),
            "diagnose_wall_s": round(float(result.stats.get("diagnosis_wall_time_s", 0.0)), 6),
            "independent_check_s": round(independent_check_s, 6),
            "end_to_end_wall_s": round(end_to_end_wall_s, 6),
        },
        "model_size": {
            "assignment_variables": int(result.stats.get("assignment_variables", 0)),
            "oncall_variables": int(result.stats.get("oncall_variables", 0)),
            "model_variables_total": int(result.stats.get("model_variables_total", 0)),
            "model_boolean_variables": int(result.stats.get("model_boolean_variables", 0)),
            "model_integer_variables": int(result.stats.get("model_integer_variables", 0)),
            "model_constraints_total": int(result.stats.get("model_constraints_total", 0)),
            "template_deltas": template_deltas,
        },
        "status": result.status,
        "publishable": result.publishable,
        "independent_hard_violations": independent_hard_violations,
        "coverage_aggregate_consistent": coverage_aggregate_consistent,
        "cross_ward_support_shifts": cross_ward_support_shifts,
        "dept_balance_measure": dept_balance_measure,
        "dept_balance_breach_count": dept_balance_breach_count,
        "stages": [
            {
                "tier": s.tier,
                "objective": s.objective,
                "bound": s.bound,
                "optimal": s.optimal,
                "seconds": round(s.seconds, 6),
            }
            for s in result.stages
        ],
        "ward_coverage_summary": ward_coverage_summary,
    }
