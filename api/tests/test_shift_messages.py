"""S15 AC-03, AC-04: shift type errors are specific and in Chinese."""

from __future__ import annotations

from conftest import Api, World, assert_problem
from wardkit import A, small_ward

BASE = A | {"code": "X"}


def errors_for(head: Api, world: World, body: dict) -> dict[str, str]:
    resp = head.post(f"/wards/{world.ward}/shift-types", body)
    problem = assert_problem(resp, 422, "VALIDATION_FAILED")
    return {e["path"]: e["message"] for e in problem["errors"]}


def test_shift_type_messages(head: Api, world: World) -> None:
    assert errors_for(head, world, BASE | {"segments": []}) == {"shift": "上班班种至少需要一个时段"}
    rest = {"code": "R", "display_name": "休", "state": "rest", "paid_minutes": 60}
    assert errors_for(head, world, rest) == {"shift": "休息或假的班种不能有时段，也不计工时"}
    zero = BASE | {"segments": [{"start": "08:00", "end": "08:00"}]}
    assert errors_for(head, world, zero) == {"segments[0]": "时段的开始和结束时间不能相同"}
    overlap = BASE | {
        "segments": [{"start": "08:00", "end": "12:00"}, {"start": "11:00", "end": "13:00"}]
    }
    messages = errors_for(head, world, overlap)
    assert list(messages.values()) == ["时段之间不能重叠"]


def test_archiving_a_referenced_shift_names_the_rules(head: Api, world: World) -> None:
    ward = small_ward(head, world)
    night = ward.shifts["N"]
    resp = head.post(f"{ward.base}/shift-types/{night['id']}/archive", {"expected_version": 1})
    body = assert_problem(resp, 409, "RULES_WOULD_BREAK")
    assert {e["rule_id"] for e in body["errors"]} >= {"cov-N", "no-A-after-N"}
    assert all("科室没有这些班种" in e["message"] for e in body["errors"])
