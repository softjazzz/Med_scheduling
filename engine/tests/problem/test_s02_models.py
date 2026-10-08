"""S02 input additions: baseline, history, new templates, priorities (S02 AC-01, AC-11, AC-12)."""

from __future__ import annotations

from typing import Any

from factories import base_problem, rule

from nsched_engine.problem import IssueCode, fingerprint, parse_problem


def issues(payload: dict[str, Any]) -> set[tuple[str, str]]:
    result = parse_problem(payload)
    assert result.problem is None, "expected validation to fail"
    return {(i.code, i.path) for i in result.issues}


def ok(payload: dict[str, Any]):
    result = parse_problem(payload)
    assert result.problem is not None, result.issues
    return result.problem


def test_soft_priorities_are_accepted_for_all_templates() -> None:
    payload = base_problem()
    payload["rules"] = [
        rule("cov", "T02", {"shifts": {"codes": ["A"]}, "min": 2}, priority="high"),
        rule(
            "elig",
            "T03",
            {"staff": {"ids": ["S01"]}, "shifts": {"codes": ["N"]}},
            priority="normal",
            weight=5,
        ),
        rule(
            "seq",
            "T05",
            {"kind": "sequence", "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}]},
            priority="low",
        ),
    ]

    assert ok(payload).rules[1].weight == 5


def test_new_templates_parse() -> None:
    payload = base_problem()
    payload["staff"][0]["params"] = {"target_minutes": 2400}
    payload["baseline"] = [{"staff_id": "S01", "date": "2026-11-02", "shift_code": "A"}]
    payload["history"] = {"ledgers": {"nights-2026": {"S01": 30, "S02": 28}}}
    payload["rules"] = [
        rule(
            "mentor",
            "T08",
            {
                "staff_a": {"labels_any": ["N1"]},
                "staff_b": {"labels_any": ["N4"]},
                "shifts": {"codes": ["A", "P"]},
                "mode": "mentor",
            },
        ),
        rule(
            "hours", "T09", {"staff": {"ids": ["S01"]}, "tolerance_minutes": 480}, priority="high"
        ),
        rule(
            "fair",
            "T10",
            {"shifts": {"tags_any": ["night"]}, "ledger_key": "nights-2026"},
            priority="high",
        ),
        rule(
            "wish",
            "T11",
            {
                "staff": {"ids": ["S02"]},
                "dates": {"weekdays": [4]},
                "shifts": {"codes": ["P"]},
                "kind": "avoid",
            },
            priority="normal",
        ),
        rule("stable", "T12", {}, priority="high"),
    ]

    problem = ok(payload)

    assert set(problem.params) == {"mentor", "hours", "fair", "wish", "stable"}


def test_stability_cannot_be_hard_and_needs_a_baseline() -> None:
    payload = base_problem()
    payload["rules"] = [rule("stable", "T12", {})]

    found = issues(payload)

    assert (IssueCode.UNSUPPORTED_PRIORITY, "rules[0].priority") in found
    assert (IssueCode.BASELINE_REQUIRED, "rules[0]") in found


def test_workload_without_target_needs_staff_targets() -> None:
    payload = base_problem()
    payload["rules"] = [rule("hours", "T09", {"staff": {"ids": ["S01", "S02"]}}, priority="high")]
    payload["staff"][0]["params"] = {"target_minutes": 2400}

    assert (IssueCode.PARAM_INVALID, "rules[0].params.target_minutes") in issues(payload)


def test_unknown_ledger_key_is_rejected() -> None:
    payload = base_problem()
    payload["rules"] = [
        rule("fair", "T10", {"shifts": {"codes": ["N"]}, "ledger_key": "x"}, priority="high")
    ]

    assert (IssueCode.UNKNOWN_LEDGER, "rules[0].params.ledger_key") in issues(payload)


def test_baseline_and_history_references_are_checked() -> None:
    payload = base_problem()
    payload["baseline"] = [
        {"staff_id": "S99", "date": "2026-11-02", "shift_code": "A"},
        {"staff_id": "S01", "date": "2026-12-02", "shift_code": "Z"},
        {"staff_id": "S02", "date": "2026-11-03", "shift_code": "A"},
        {"staff_id": "S02", "date": "2026-11-03", "shift_code": "P"},
    ]
    payload["history"] = {
        "tail": [
            {"staff_id": "S01", "date": "2026-11-01", "shift_code": "N"},
            {"staff_id": "S01", "date": "2026-10-10", "shift_code": "A"},  # > 14 days before
            {"staff_id": "S02", "date": "2026-11-02", "shift_code": "A"},  # inside horizon
            {"staff_id": "S01", "date": "2026-11-01", "shift_code": "A"},  # duplicate
        ],
        "ledgers": {"n": {"S77": 3}},
    }

    found = issues(payload)

    assert (IssueCode.UNKNOWN_STAFF, "baseline[0].staff_id") in found
    assert (IssueCode.UNKNOWN_SHIFT, "baseline[1].shift_code") in found
    assert (IssueCode.DATE_OUT_OF_HORIZON, "baseline[1].date") in found
    assert (IssueCode.DUPLICATE_CELL, "baseline[3]") in found
    assert (IssueCode.HISTORY_OUT_OF_RANGE, "history.tail[1].date") in found
    assert (IssueCode.HISTORY_OUT_OF_RANGE, "history.tail[2].date") in found
    assert (IssueCode.DUPLICATE_CELL, "history.tail[3]") in found
    assert (IssueCode.UNKNOWN_STAFF, "history.ledgers.n.S77") in found


def test_pairing_param_rules() -> None:
    payload = base_problem()
    payload["rules"] = [
        rule(
            "pair",
            "T08",
            {
                "staff_a": {"ids": ["S01"]},
                "staff_b": {"ids": ["S02"]},
                "shifts": {"codes": ["A"]},
                "mode": "friends",
            },
        )
    ]

    assert any(code == IssueCode.PARAM_INVALID for code, _ in issues(payload))


def test_fingerprint_covers_baseline_and_history() -> None:
    base = base_problem()
    with_baseline = base_problem(
        baseline=[{"staff_id": "S01", "date": "2026-11-02", "shift_code": "A"}]
    )
    with_history = base_problem(
        history={"tail": [{"staff_id": "S01", "date": "2026-11-01", "shift_code": "N"}]}
    )

    prints = {fingerprint(ok(p)) for p in (base, with_baseline, with_history)}

    assert len(prints) == 3
