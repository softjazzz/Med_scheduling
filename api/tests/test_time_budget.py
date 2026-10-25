"""S07-Q7 / AC-22: time budget per joint team size, and the request limits."""

from __future__ import annotations

import pytest
from conftest import Api, World, assert_problem
from wardkit import make_period, small_ward

from nsched_api.jobs import time_budget


@pytest.mark.parametrize(
    ("n_staff", "total"),
    [(1, 25), (50, 25), (51, 50), (100, 50), (101, 300), (200, 300), (201, 300), (400, 300)],
)
def test_budget_per_team_size(n_staff: int, total: int) -> None:
    assert time_budget(n_staff) == {
        "time_limit_s": total,
        "solve_s": total - 3,
        "diagnose_s": round(total * 0.6),
    }


def test_a_shorter_request_wins_and_a_longer_one_is_capped_by_the_tier() -> None:
    assert time_budget(150, 60)["time_limit_s"] == 60
    assert time_budget(80, 300)["time_limit_s"] == 50
    assert time_budget(40, 300)["time_limit_s"] == 25
    assert time_budget(200, 300)["time_limit_s"] == 300


def test_generation_accepts_up_to_300_seconds(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=3, rules=[])
    period = make_period(ward)
    path = f"{ward.base}/periods/{period['id']}/solve-jobs"
    assert_problem(head.post(path, {"time_limit_s": 301}), 422, "VALIDATION_FAILED")
    assert_problem(head.post(path, {"time_limit_s": 4}), 422, "VALIDATION_FAILED")
    accepted = head.post(path, {"time_limit_s": 300})
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["time_limit_s"] == 25  # still capped by the small team's tier


def test_repair_accepts_up_to_300_seconds(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=3, rules=[])
    period = make_period(ward)
    path = f"{ward.base}/periods/{period['id']}/repairs"
    body = {
        "staff_id": ward.staff[0]["id"],
        "start_date": "2026-12-08",
        "end_date": "2026-12-08",
        "expected_version": 1,
    }
    assert_problem(head.post(path, body | {"time_limit_s": 301}), 422, "VALIDATION_FAILED")
    # the body is valid; the period itself is not published yet
    assert_problem(head.post(path, body | {"time_limit_s": 300}), 409, "PERIOD_NOT_PUBLISHED")
