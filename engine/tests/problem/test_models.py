"""Problem model structure (S01 AC-03 and segment semantics)."""

from __future__ import annotations

from datetime import time

import pytest
from factories import base_problem

from nsched_engine.problem import IssueCode, Segment, parse_problem


def test_valid_problem_parses_without_issues() -> None:
    result = parse_problem(base_problem())

    assert result.issues == ()
    assert result.problem is not None
    assert [s.code for s in result.problem.shift_types][:3] == ["A", "P", "N"]


@pytest.mark.parametrize("field", ["name", "display_name", "full_name"])
def test_staff_rejects_personal_name_fields(field: str) -> None:
    # AC-03: staff are identified by codes only; unknown fields are rejected.
    payload = base_problem()
    payload["staff"][0][field] = "张三"

    result = parse_problem(payload)

    assert result.problem is None
    assert any(
        i.code == IssueCode.SCHEMA_INVALID and i.path == f"staff[0].{field}" for i in result.issues
    )


def test_staff_model_has_no_name_like_fields() -> None:
    from nsched_engine.problem import Staff

    assert not {"name", "display_name", "full_name"} & set(Staff.model_fields)


def test_structural_errors_are_all_reported_at_once() -> None:
    payload = base_problem()
    payload["shift_types"][0]["state"] = "working"
    payload["staff"][1]["labels"] = "N1"
    del payload["horizon"]["end"]

    result = parse_problem(payload)

    paths = {i.path for i in result.issues if i.code == IssueCode.SCHEMA_INVALID}
    assert {"shift_types[0].state", "staff[1].labels", "horizon.end"} <= paths


@pytest.mark.parametrize(
    ("start", "end", "offset", "expected"),
    [
        ("08:00", "16:00", 0, (480, 960)),
        ("16:00", "00:00", 0, (960, 1440)),
        ("22:00", "06:00", 0, (1320, 1800)),
        ("06:00", "08:00", 1, (1800, 1920)),
    ],
)
def test_segment_absolute_minutes(
    start: str, end: str, offset: int, expected: tuple[int, int]
) -> None:
    seg = Segment(start=time.fromisoformat(start), end=time.fromisoformat(end), day_offset=offset)

    assert seg.absolute_minutes() == expected
