"""S30 T1: problem model, template params, semantic validation, index, and fingerprint."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from nsched_engine.index import ProblemIndex, shift_bounds
from nsched_engine.problem.fingerprint import fingerprint
from nsched_engine.problem.issues import IssueCode
from nsched_engine.problem.models import Segment
from nsched_engine.problem.validate import parse_problem


def _base_problem(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-11-02", "end": "2026-11-08"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "N",
                "display_name": "夜班",
                "state": "work",
                "segments": [{"start": "22:00", "end": "08:00"}],
                "paid_minutes": 600,
                "tags": ["night"],
            },
            {"code": "R", "display_name": "休", "state": "rest"},
            {
                "code": "SB",
                "display_name": "备班",
                "state": "work",
                "slot": "standby",
                "segments": [{"start": "18:00", "end": "22:00"}],
                "paid_minutes": 0,
                "tags": ["oncall"],
            },
            {
                "code": "OC",
                "display_name": "仅听班",
                "state": "oncall_only",
                "slot": "primary",
                "counts_as_rest_day": False,
                "counts_as_work_day": False,
            },
        ],
        "staff": [
            {"id": "N01", "labels": ["senior"]},
            {"id": "N02", "labels": ["intern"]},
        ],
        "rules": [],
    }
    data.update(overrides)
    return data


def test_legacy_single_shift_fingerprint_unchanged_with_default_s30_fields() -> None:
    """Adding S30 fields with default values must not alter legacy fingerprints."""
    legacy_raw: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-11-02", "end": "2026-11-08"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {"code": "R", "display_name": "休", "state": "rest"},
        ],
        "staff": [{"id": "N01", "labels": ["senior"]}],
        "rules": [
            {
                "id": "r-elig",
                "template": "T03",
                "priority": "hard",
                "business_label": "资格",
                "params": {
                    "staff": {"ids": ["N01"]},
                    "shifts": {"codes": ["A"]},
                    "mode": "deny",
                },
            },
            {
                "id": "r-cnt",
                "template": "T06",
                "priority": "hard",
                "business_label": "月计数",
                "params": {
                    "staff": {},
                    "basis": "shifts",
                    "shifts": {"codes": ["A"]},
                    "window": "month",
                    "max": 8,
                },
            },
            {
                "id": "r-pair",
                "template": "T08",
                "priority": "hard",
                "business_label": "带教",
                "params": {
                    "staff_a": {"ids": ["N01"]},
                    "staff_b": {"ids": ["N01"]},
                    "shifts": {"codes": ["A"]},
                    "mode": "mentor",
                },
            },
        ],
    }
    with_explicit_defaults = {
        **legacy_raw,
        "enforce_segment_overlap": False,
        "staff": [{"id": "N01", "labels": ["senior"], "counts_for_coverage": True}],
        "history": {
            "tail": [],
            "ledgers": {},
            "external_published_nights": [],
            "replaced_assignment_ids": [],
        },
        "rules": [
            {
                **legacy_raw["rules"][0],
                "params": {**legacy_raw["rules"][0]["params"], "ranges": None},
            },
            {
                **legacy_raw["rules"][1],
                "params": {
                    **legacy_raw["rules"][1]["params"],
                    "include_external_published_nights": False,
                },
            },
            {
                **legacy_raw["rules"][2],
                "params": {**legacy_raw["rules"][2]["params"], "max_mentees_per_mentor": None},
            },
        ],
    }

    res_legacy = parse_problem(legacy_raw)
    res_defaults = parse_problem(with_explicit_defaults)
    assert res_legacy.ok and res_legacy.problem is not None
    assert res_defaults.ok and res_defaults.problem is not None
    assert fingerprint(res_legacy.problem) == fingerprint(res_defaults.problem)

    # Enabling enforce_segment_overlap or counts_for_coverage=False changes fingerprint
    flipped = parse_problem({**legacy_raw, "enforce_segment_overlap": True})
    assert flipped.ok and flipped.problem is not None
    assert fingerprint(flipped.problem) != fingerprint(res_legacy.problem)


def test_t03_ranges_validation() -> None:
    # Existing T03 without ranges must not crash (validate.py ranges=None guard)
    ok_none = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-t03-none",
                    "template": "T03",
                    "business_label": "全周期禁夜班",
                    "params": {
                        "staff": {"ids": ["N01"]},
                        "shifts": {"codes": ["N"]},
                        "mode": "deny",
                    },
                }
            ]
        )
    )
    assert ok_none.ok

    # Valid ranges (can extend outside horizon)
    ok_ranges = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-t03-rng",
                    "template": "T03",
                    "business_label": "区间禁夜班",
                    "params": {
                        "staff": {"ids": ["N01"]},
                        "shifts": {"codes": ["N"]},
                        "mode": "deny",
                        "ranges": [{"start": "2026-11-01", "end": "2026-11-05"}],
                    },
                }
            ]
        )
    )
    assert ok_ranges.ok

    # Empty ranges rejected
    bad_empty = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-t03-empty",
                    "template": "T03",
                    "business_label": "空区间",
                    "params": {
                        "staff": {"ids": ["N01"]},
                        "shifts": {"codes": ["N"]},
                        "ranges": [],
                    },
                }
            ]
        )
    )
    assert not bad_empty.ok
    assert any(i.code == IssueCode.PARAM_OUT_OF_RANGE for i in bad_empty.issues)

    # Inverted range rejected
    bad_inv = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-t03-inv",
                    "template": "T03",
                    "business_label": "倒置区间",
                    "params": {
                        "staff": {"ids": ["N01"]},
                        "shifts": {"codes": ["N"]},
                        "ranges": [{"start": "2026-11-06", "end": "2026-11-03"}],
                    },
                }
            ]
        )
    )
    assert not bad_inv.ok
    assert any(i.code == IssueCode.DATE_RANGE_INVERTED for i in bad_inv.issues)


def test_t05_min_shift_interval_validation() -> None:
    ok = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-t05-48h",
                    "template": "T05",
                    "business_label": "48h夜班间隔",
                    "params": {
                        "kind": "min_shift_interval",
                        "shifts": {"tags_any": ["night"]},
                        "min_interval_hours": 48,
                    },
                }
            ]
        )
    )
    assert ok.ok

    bad_hours = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-t05-bad",
                    "template": "T05",
                    "business_label": "超范围间隔",
                    "params": {
                        "kind": "min_shift_interval",
                        "shifts": {"codes": ["N"]},
                        "min_interval_hours": 97,
                    },
                }
            ]
        )
    )
    assert not bad_hours.ok
    assert any(i.code == IssueCode.PARAM_OUT_OF_RANGE for i in bad_hours.issues)


def test_t06_day_window_and_external_nights_validation() -> None:
    ok_day = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-day-min",
                    "template": "T06",
                    "business_label": "单日工时上限",
                    "params": {
                        "basis": "minutes",
                        "window": "day",
                        "max": 720,
                    },
                }
            ]
        )
    )
    assert ok_day.ok

    bad_day_wd = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-day-wd",
                    "template": "T06",
                    "business_label": "单日误传window_days",
                    "params": {
                        "basis": "minutes",
                        "window": "day",
                        "window_days": 2,
                        "max": 720,
                    },
                }
            ]
        )
    )
    assert not bad_day_wd.ok
    assert any(i.code == IssueCode.PARAM_OUT_OF_RANGE for i in bad_day_wd.issues)

    ok_ext = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-month-ext",
                    "template": "T06",
                    "business_label": "自然月夜班上限",
                    "params": {
                        "basis": "shifts",
                        "shifts": {"codes": ["N"]},
                        "window": "month",
                        "max": 8,
                        "include_external_published_nights": True,
                    },
                }
            ]
        )
    )
    assert ok_ext.ok

    bad_ext = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-week-ext",
                    "template": "T06",
                    "business_label": "周窗口误开外部夜班",
                    "params": {
                        "basis": "shifts",
                        "shifts": {"codes": ["N"]},
                        "window": "week",
                        "max": 4,
                        "include_external_published_nights": True,
                    },
                }
            ]
        )
    )
    assert not bad_ext.ok
    assert any(i.code == IssueCode.PARAM_OUT_OF_RANGE for i in bad_ext.issues)


def test_t08_max_mentees_per_mentor_validation() -> None:
    ok = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-mentor",
                    "template": "T08",
                    "business_label": "带教1对2",
                    "params": {
                        "staff_a": {"ids": ["N02"]},
                        "staff_b": {"ids": ["N01"]},
                        "shifts": {"codes": ["A"]},
                        "mode": "mentor",
                        "max_mentees_per_mentor": 2,
                    },
                }
            ]
        )
    )
    assert ok.ok

    bad_mode = parse_problem(
        _base_problem(
            rules=[
                {
                    "id": "r-apart-cap",
                    "template": "T08",
                    "business_label": "非mentor模式传带教上限",
                    "params": {
                        "staff_a": {"ids": ["N02"]},
                        "staff_b": {"ids": ["N01"]},
                        "shifts": {"codes": ["A"]},
                        "mode": "apart",
                        "max_mentees_per_mentor": 2,
                    },
                }
            ]
        )
    )
    assert not bad_mode.ok
    assert any(i.code == IssueCode.PARAM_OUT_OF_RANGE for i in bad_mode.issues)


def test_external_published_nights_and_oncall_validation() -> None:
    # Duplicate assignment_id & unknown staff rejected
    bad = parse_problem(
        _base_problem(
            history={
                "external_published_nights": [
                    {
                        "assignment_id": "A-1",
                        "staff_id": "N01",
                        "date": "2026-11-01",
                        "shift_code": "N",
                    },
                    {
                        "assignment_id": "A-1",
                        "staff_id": "GHOST",
                        "date": "2026-11-01",
                        "shift_code": "UNKNOWN_N",
                    },
                ]
            }
        )
    )
    assert not bad.ok
    codes = {i.code for i in bad.issues}
    assert IssueCode.DUPLICATE_CELL in codes
    assert IssueCode.UNKNOWN_STAFF in codes
    assert IssueCode.UNKNOWN_SHIFT in codes

    # Cross-ward unknown shift_code is ALLOWED when segments are provided
    ok_cross_ward = parse_problem(
        _base_problem(
            history={
                "external_published_nights": [
                    {
                        "assignment_id": "B-1",
                        "staff_id": "N01",
                        "date": "2026-11-01",
                        "shift_code": "WARD_B_NIGHT",
                        "segments": [{"start": "22:00", "end": "08:00"}],
                        "source_ward_id": "WARD-B",
                    },
                    {
                        "assignment_id": "A-replaced",
                        "staff_id": "N01",
                        "date": "2026-11-03",
                        "shift_code": "N",
                        "source_ward_id": "WARD-A",
                    },
                ],
                "replaced_assignment_ids": ["A-replaced"],
            }
        )
    )
    assert ok_cross_ward.ok and ok_cross_ward.problem is not None
    idx = ProblemIndex.build(ok_cross_ward.problem)
    eff = idx.effective_external_nights()
    assert [r.assignment_id for r in eff] == ["B-1"]
    assert [r.assignment_id for r in idx.external_nights_for_staff("N01")] == ["B-1"]

    # oncall_fixed slot mismatch rejected
    bad_oc = parse_problem(
        _base_problem(
            oncall_fixed=[
                {
                    "staff_id": "N01",
                    "date": "2026-11-02",
                    "shift_code": "SB",
                    "slot": "oncall_tier2",
                }
            ]
        )
    )
    assert not bad_oc.ok
    assert any(i.code == IssueCode.SHIFT_STATE_MISMATCH for i in bad_oc.issues)


def test_shift_bounds_multi_segment() -> None:
    segs = (
        Segment(start=time(20, 0), end=time(0, 0), day_offset=0),
        Segment(start=time(4, 0), end=time(9, 0), day_offset=1),
    )
    start_dt, end_dt = shift_bounds(segs, date(2026, 11, 2))
    assert start_dt == datetime(2026, 11, 2, 20, 0)
    assert end_dt == datetime(2026, 11, 3, 9, 0)
