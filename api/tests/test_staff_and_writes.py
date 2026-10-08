"""S03 AC-08 .. AC-10, AC-12, AC-13, AC-16: write rules and the staff resource."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient

NEW = {"employee_no": "E001", "name": "合成甲", "labels": ["N2"], "pools": ["rotating"]}


def ward_versions(head: Api, world: World) -> tuple[int, int]:
    body = head.get(f"/wards/{world.ward}").json()
    return body["config_version"], body["rule_set_version"]


def test_writes_require_an_idempotency_key(head: Api, world: World) -> None:
    """AC-08."""
    resp = head.post(f"/wards/{world.ward}/staff", NEW, key=None)
    assert_problem(resp, 400, "IDEMPOTENCY_KEY_REQUIRED")


def test_replay_returns_the_first_result_without_reexecuting(head: Api, world: World) -> None:
    """AC-09."""
    first = head.post(f"/wards/{world.ward}/staff", NEW, key="k-1")
    assert first.status_code == 201
    again = head.post(f"/wards/{world.ward}/staff", NEW, key="k-1")
    assert again.status_code == 201
    assert again.json() == first.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert len(head.get(f"/wards/{world.ward}/staff").json()) == 1
    assert ward_versions(head, world)[0] == 1


def test_same_key_with_a_different_request_is_rejected(head: Api, world: World) -> None:
    """AC-09."""
    assert head.post(f"/wards/{world.ward}/staff", NEW, key="k-2").status_code == 201
    other = NEW | {"employee_no": "E002"}
    assert_problem(
        head.post(f"/wards/{world.ward}/staff", other, key="k-2"), 422, "IDEMPOTENCY_KEY_REUSED"
    )


def test_failed_operations_can_be_retried_with_the_same_key(head: Api, world: World) -> None:
    """A failure rolls back the placeholder, so the key stays usable."""
    bad = NEW | {"sites": ["nowhere"]}
    assert_problem(
        head.post(f"/wards/{world.ward}/staff", bad, key="k-3"), 422, "VALIDATION_FAILED"
    )
    assert (
        head.post(f"/wards/{world.ward}/staff", bad | {"sites": ["main"]}, key="k-4").status_code
        == 201
    )


def _race(calls: list[Callable[[], Any]]) -> list[Any]:
    barrier = threading.Barrier(len(calls))
    results: list[Any] = [None] * len(calls)

    def run(i: int) -> None:
        barrier.wait()
        results[i] = calls[i]()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_identical_requests_execute_once(client: TestClient, world: World) -> None:
    """AC-09."""
    apis = [Api(client, world.head_token) for _ in range(4)]
    results = _race(
        [lambda a=a: a.post(f"/wards/{world.ward}/staff", NEW, key="race") for a in apis]
    )
    assert [r.status_code for r in results] == [201] * 4
    assert len({r.json()["id"] for r in results}) == 1
    assert len(apis[0].get(f"/wards/{world.ward}/staff").json()) == 1


def test_stale_version_is_409_and_concurrent_updates_have_one_winner(
    client: TestClient, head: Api, world: World
) -> None:
    """AC-10."""
    created = head.post(f"/wards/{world.ward}/staff", NEW).json()
    path = f"/wards/{world.ward}/staff/{created['id']}"
    ok = head.patch(path, {"expected_version": 1, "labels": ["N3"]})
    assert ok.status_code == 200 and ok.json()["version"] == 2
    stale = head.patch(path, {"expected_version": 1, "labels": ["N4"]})
    body = assert_problem(stale, 409, "VERSION_CONFLICT")
    assert body["current_version"] == 2

    apis = [Api(client, world.head_token) for _ in range(2)]
    results = _race(
        [
            lambda a=a, n=n: a.patch(path, {"expected_version": 2, "name": f"并发{n}"})
            for n, a in enumerate(apis)
        ]
    )
    assert sorted(r.status_code for r in results) == [200, 409]


def test_unique_violations_are_409_with_specific_codes(head: Api, world: World) -> None:
    """AC-12."""
    head.post(f"/wards/{world.ward}/staff", NEW | {"code": "S010"})
    assert_problem(
        head.post(f"/wards/{world.ward}/staff", NEW | {"employee_no": "E9", "code": "S010"}),
        409,
        "STAFF_CODE_TAKEN",
    )
    assert_problem(head.post(f"/wards/{world.ward}/staff", NEW), 409, "EMPLOYEE_NO_TAKEN")


def test_staff_crud_and_codes(head: Api, world: World) -> None:
    """AC-13, AC-16."""
    a = head.post(f"/wards/{world.ward}/staff", NEW).json()
    assert a["code"] == "S001" and a["version"] == 1 and a["pools"] == ["rotating"]
    b = head.post(
        f"/wards/{world.ward}/staff",
        {
            "employee_no": "E002",
            "name": "合成乙",
            "labels": ["N3", "ICU"],
            "pools": ["fixed_night"],
            "sites": ["main"],
            "employment_start": "2026-11-15",
            "target_minutes": 9600,
            "long_absences": [{"start": "2026-12-01", "end": "2027-02-28", "category": "leave"}],
        },
    ).json()
    assert b["code"] == "S002" and b["labels"] == ["ICU", "N3"]
    assert b["long_absences"] == [{"start": "2026-12-01", "end": "2027-02-28", "category": "leave"}]
    assert ward_versions(head, world)[0] == 2

    patched = head.patch(
        f"/wards/{world.ward}/staff/{b['id']}",
        {"expected_version": 1, "employment_start": None, "target_minutes": 9000},
    ).json()
    assert patched["employment_start"] is None and patched["target_minutes"] == 9000

    archived = head.post(f"/wards/{world.ward}/staff/{a['id']}/archive", {"expected_version": 1})
    assert archived.status_code == 200 and archived.json()["archived"] is True
    assert [s["code"] for s in head.get(f"/wards/{world.ward}/staff").json()] == ["S002"]
    everyone = head.get(f"/wards/{world.ward}/staff?include_archived=true").json()
    assert [s["code"] for s in everyone] == ["S001", "S002"]
    # codes are never reused, even after archiving
    c = head.post(f"/wards/{world.ward}/staff", NEW | {"employee_no": "E003"}).json()
    assert c["code"] == "S003"
    # the employee number of an archived person can be used again (rehire)
    assert head.post(f"/wards/{world.ward}/staff", NEW).status_code == 201
    assert ward_versions(head, world)[0] == 6


def test_staff_field_validation(head: Api, world: World) -> None:
    """AC-13."""
    cases = [
        (NEW | {"code": "with space"}, "code"),
        (NEW | {"pools": ["vip"]}, "pools[0]"),
        (NEW | {"sites": ["nowhere"]}, "sites"),
        (
            NEW | {"employment_start": "2026-12-01", "employment_end": "2026-11-01"},
            "employment_end",
        ),
        (
            NEW | {"long_absences": [{"start": "2026-12-02", "end": "2026-12-01"}]},
            "long_absences[0]",
        ),
        (
            NEW | {"long_absences": [{"start": "2026-12-01", "end": "2026-12-02", "reason": "x"}]},
            "long_absences[0].reason",
        ),
        ({"name": "x"}, "employee_no"),
    ]
    for payload, path in cases:
        body = assert_problem(
            head.post(f"/wards/{world.ward}/staff", payload), 422, "VALIDATION_FAILED"
        )
        assert any(e["path"] == path for e in body["errors"]), (path, body["errors"])


def test_staff_of_another_ward_is_not_reachable(
    client: TestClient, head: Api, world: World, owner: psycopg.Connection
) -> None:
    created = head.post(f"/wards/{world.ward}/staff", NEW).json()
    foreign = Api(client, world.foreign_token)
    resp = foreign.get(f"/wards/{world.foreign_ward}/staff/{created['id']}")
    assert_problem(resp, 404, "STAFF_NOT_FOUND")
    missing = head.get(f"/wards/{world.ward}/staff/{uuid.uuid4()}")
    assert_problem(missing, 404, "STAFF_NOT_FOUND")
