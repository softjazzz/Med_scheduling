"""Problem fingerprint stability (S01 AC-04)."""

from __future__ import annotations

from typing import Any

from factories import base_problem

from nsched_engine.problem import fingerprint, parse_problem


def fp(payload: dict[str, Any]) -> str:
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    return fingerprint(parsed.problem)


def test_fingerprint_format() -> None:
    value = fp(base_problem())

    assert value.startswith("sha256:") and len(value) == len("sha256:") + 64


def test_absent_monthly_nth_weekdays_preserves_the_legacy_v1_fingerprint() -> None:
    assert fp(base_problem()) == (
        "sha256:6430e72819b02680df82e3d60b550c26e8bba19cfd76b62fb654d0ffdebb32cd"
    )


def test_fingerprint_ignores_order_of_set_like_collections() -> None:
    a = base_problem()
    b = base_problem()
    b["shift_types"].reverse()
    b["staff"].reverse()
    b["staff"][0]["labels"] = list(reversed(b["staff"][0]["labels"] + ["mentor"]))
    a["staff"][-1]["labels"] = a["staff"][-1]["labels"] + ["mentor"]
    b["shift_types"][0]["tags"] = ["off"]  # same content, reversed list position only
    a["rules"].append(
        {
            "id": "n-elig",
            "template": "T03",
            "business_label": "夜班资格",
            "params": {"staff": {"labels_any": ["N1", "N2"]}, "shifts": {"codes": ["N"]}},
        }
    )
    b["rules"].insert(
        0,
        {
            "id": "n-elig",
            "template": "T03",
            "business_label": "夜班资格",
            "params": {"shifts": {"codes": ["N"]}, "staff": {"labels_any": ["N2", "N1"]}},
        },
    )

    assert fp(a) == fp(b)


def test_fingerprint_normalizes_monthly_nth_weekdays() -> None:
    a = base_problem()
    b = base_problem()
    a["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [
            {"ordinal": 3, "weekday": 4},
            {"ordinal": 1, "weekday": 0},
        ]
    }
    b["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [
            {"ordinal": 1, "weekday": 0},
            {"ordinal": 3, "weekday": 4},
            {"ordinal": 1, "weekday": 0},
        ]
    }

    assert fp(a) == fp(b)


def test_absent_and_explicit_null_monthly_nth_weekdays_have_the_same_fingerprint() -> None:
    absent = base_problem()
    explicit_null = base_problem()
    explicit_null["rules"][0]["params"]["dates"] = {"monthly_nth_weekdays": None}

    assert fp(absent) == fp(explicit_null)


def test_empty_monthly_nth_weekdays_remains_distinct_when_explicitly_allowed() -> None:
    absent = base_problem()
    explicit_empty = base_problem()
    absent["rules"][0]["allow_empty"] = True
    explicit_empty["rules"][0]["allow_empty"] = True
    explicit_empty["rules"][0]["params"]["dates"] = {"monthly_nth_weekdays": []}

    assert fp(absent) != fp(explicit_empty)


def test_actual_monthly_nth_weekday_changes_the_fingerprint() -> None:
    first_monday = base_problem()
    second_monday = base_problem()
    first_monday["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]
    }
    second_monday["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [{"ordinal": 2, "weekday": 0}]
    }

    assert fp(first_monday) != fp(second_monday)


def test_fingerprint_fills_param_defaults() -> None:
    explicit = base_problem()
    explicit["rules"][0]["params"]["staff"] = {}
    implicit = base_problem()

    assert fp(explicit) == fp(implicit)


def test_semantic_changes_change_the_fingerprint() -> None:
    base = fp(base_problem())
    variants: list[dict[str, Any]] = []

    v = base_problem()
    v["rules"][0]["params"]["min"] = 2
    variants.append(v)

    v = base_problem()
    v["staff"][0]["labels"] = ["N4"]
    variants.append(v)

    v = base_problem()
    v["shift_types"][0]["segments"] = [{"start": "07:30", "end": "16:00"}]
    variants.append(v)

    v = base_problem()
    v["horizon"]["end"] = "2026-11-09"
    variants.append(v)

    v = base_problem()
    v["fixed"] = [{"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "locked"}]
    variants.append(v)

    fingerprints = [fp(x) for x in variants]
    assert base not in fingerprints
    assert len(set(fingerprints)) == len(fingerprints)
