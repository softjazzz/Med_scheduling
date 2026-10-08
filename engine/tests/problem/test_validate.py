"""Semantic validation (S01 AC-01, AC-02)."""

from __future__ import annotations

from typing import Any

from factories import base_problem

from nsched_engine.problem import IssueCode, parse_problem


def codes_at(payload: dict[str, Any]) -> set[tuple[str, str]]:
    result = parse_problem(payload)
    assert result.problem is None, "expected validation to fail"
    return {(i.code, i.path) for i in result.issues}


def test_semantic_errors_are_all_reported_at_once() -> None:
    # AC-01: many independent semantic mistakes in one payload -> all reported together.
    payload = base_problem()
    payload["shift_types"][1]["code"] = "A"  # duplicate code
    payload["shift_types"][2]["segments"] = [{"start": "08:00", "end": "08:00"}]  # zero length
    payload["shift_types"][0]["segments"] = [
        {"start": "08:00", "end": "12:00"},
        {"start": "11:00", "end": "16:00"},
    ]  # overlap
    payload["rules"].append(
        {
            "id": "only-n9",
            "template": "T03",
            "business_label": "N9 才能上夜班",
            "params": {"staff": {"labels_any": ["N9"]}, "shifts": {"codes": ["X"]}, "mode": "only"},
        }
    )
    payload["rules"].append(
        {
            "id": "cov-site",
            "template": "T02",
            "business_label": "分院区白班",
            "params": {"shifts": {"sites": ["branch"]}, "min": -1},
        }
    )
    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-12-01", "shift_code": "A", "reason": "locked"}
    ]

    found = codes_at(payload)

    expected = {
        (IssueCode.DUPLICATE_SHIFT_CODE, "shift_types[1].code"),
        (IssueCode.SEGMENT_ZERO_LENGTH, "shift_types[2].segments[0]"),
        (IssueCode.SEGMENT_OVERLAP, "shift_types[0].segments[1]"),
        (IssueCode.UNKNOWN_LABEL, "rules[1].params.staff.labels_any"),
        (IssueCode.UNKNOWN_SHIFT, "rules[1].params.shifts.codes"),
        (IssueCode.UNKNOWN_SITE, "rules[2].params.shifts.sites"),
        (IssueCode.PARAM_OUT_OF_RANGE, "rules[2].params.min"),
        (IssueCode.DATE_OUT_OF_HORIZON, "fixed[0].date"),
    }
    assert expected <= found


def test_horizon_longer_than_62_days_is_rejected() -> None:
    payload = base_problem(horizon={"start": "2026-11-01", "end": "2027-01-02"})

    assert (IssueCode.HORIZON_TOO_LONG, "horizon") in codes_at(payload)


def test_inverted_ranges_are_rejected() -> None:
    payload = base_problem(horizon={"start": "2026-11-08", "end": "2026-11-02"})
    payload["staff"][0]["long_absences"] = [{"start": "2026-11-05", "end": "2026-11-03"}]

    found = codes_at(payload)

    assert (IssueCode.DATE_RANGE_INVERTED, "horizon") in found
    assert (IssueCode.DATE_RANGE_INVERTED, "staff[0].long_absences[0]") in found


def test_shift_state_must_match_segments() -> None:
    payload = base_problem()
    payload["shift_types"][0]["segments"] = []  # work without segments
    payload["shift_types"][4]["paid_minutes"] = 480  # rest with paid minutes

    found = codes_at(payload)

    assert (IssueCode.SHIFT_STATE_MISMATCH, "shift_types[0]") in found
    assert (IssueCode.SHIFT_STATE_MISMATCH, "shift_types[4]") in found


def test_duplicate_ids_are_rejected() -> None:
    payload = base_problem()
    payload["staff"][1]["id"] = "S01"
    payload["rules"].append(dict(payload["rules"][0]))
    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "P", "reason": "published"},
    ]

    found = codes_at(payload)

    assert (IssueCode.DUPLICATE_STAFF_ID, "staff[1].id") in found
    assert (IssueCode.DUPLICATE_RULE_ID, "rules[1].id") in found
    assert (IssueCode.DUPLICATE_FIXED, "fixed[1]") in found


def test_fixed_must_reference_known_staff_and_shift() -> None:
    payload = base_problem()
    payload["fixed"] = [
        {"staff_id": "S99", "date": "2026-11-02", "shift_code": "Z", "reason": "locked"}
    ]

    found = codes_at(payload)

    assert (IssueCode.UNKNOWN_STAFF, "fixed[0].staff_id") in found
    assert (IssueCode.UNKNOWN_SHIFT, "fixed[0].shift_code") in found


def test_unknown_template_and_unsupported_priority() -> None:
    payload = base_problem()
    payload["rules"][0]["template"] = "T99"
    payload["rules"].append(
        {
            "id": "stable",
            "template": "T12",
            "priority": "hard",  # S02: soft priorities allowed, but T12 can never be hard
            "business_label": "尽量少改动",
            "params": {},
        }
    )

    found = codes_at(payload)

    assert (IssueCode.UNSUPPORTED_TEMPLATE, "rules[0].template") in found
    assert (IssueCode.UNSUPPORTED_PRIORITY, "rules[1].priority") in found


def test_param_bounds_and_relations() -> None:
    payload = base_problem()
    payload["rules"] = [
        {
            "id": "cov",
            "template": "T02",
            "business_label": "白班人数",
            "params": {"shifts": {"codes": ["A"]}, "min": 3, "max": 2},
        },
        {
            "id": "cnt",
            "template": "T06",
            "business_label": "滚动窗口",
            "params": {"window": "rolling", "window_days": 1, "basis": "work_days", "max": 5},
        },
        {
            "id": "run",
            "template": "T07",
            "business_label": "连续夜班",
            "params": {"shifts": {"tags_any": ["night"]}, "min_run": 3, "max_run": 2},
        },
        {
            "id": "seq",
            "template": "T05",
            "business_label": "缺少步骤",
            "params": {"kind": "sequence", "steps": [{"tags_any": ["night"]}]},
        },
    ]

    found = codes_at(payload)

    assert (IssueCode.PARAM_OUT_OF_RANGE, "rules[0].params") in found
    assert (IssueCode.PARAM_OUT_OF_RANGE, "rules[1].params.window_days") in found
    assert (IssueCode.PARAM_OUT_OF_RANGE, "rules[2].params") in found
    assert (IssueCode.PARAM_OUT_OF_RANGE, "rules[3].params.sequence.steps") in found


def test_missing_required_param_is_reported() -> None:
    payload = base_problem()
    payload["rules"][0]["params"] = {"min": 1}  # T02 requires shifts

    assert (IssueCode.PARAM_INVALID, "rules[0].params.shifts") in codes_at(payload)


def test_empty_selection_is_rejected_unless_allowed() -> None:
    # AC-02: a selector that matches nothing is almost always a mistake.
    payload = base_problem()
    payload["rules"][0]["params"] = {
        "staff": {"labels_all": ["N1", "N4"]},  # nobody holds both
        "shifts": {"codes": ["A"]},
        "min": 1,
    }

    assert (IssueCode.EMPTY_SELECTION, "rules[0].params.staff") in codes_at(payload)

    payload["rules"][0]["allow_empty"] = True
    assert parse_problem(payload).problem is not None


def test_date_selector_must_stay_within_horizon() -> None:
    payload = base_problem()
    payload["rules"][0]["params"]["dates"] = {"dates": ["2026-11-03", "2026-11-20"]}

    assert (IssueCode.DATE_OUT_OF_HORIZON, "rules[0].params.dates.dates") in codes_at(payload)


def test_leave_ranges_may_extend_beyond_horizon() -> None:
    payload = base_problem()
    payload["rules"].append(
        {
            "id": "leave",
            "template": "T04",
            "business_label": "S02 请假",
            "params": {
                "staff": {"ids": ["S02"]},
                "ranges": [{"start": "2026-10-28", "end": "2026-11-03"}],
            },
        }
    )

    assert parse_problem(payload).problem is not None
