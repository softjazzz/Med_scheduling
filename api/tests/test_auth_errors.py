"""S03 AC-04 .. AC-07, AC-11, AC-12: authentication, authorization, error format."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nsched_api import admin


def test_every_response_has_a_trace_id(head: Api) -> None:
    resp = head.get("/me")
    assert resp.status_code == 200
    assert len(resp.headers["X-Trace-Id"]) >= 16


def test_me_returns_identity_from_token(head: Api, world: World) -> None:
    body = head.get("/me").json()
    assert body["role"] == "head_nurse"
    assert [w["id"] for w in body["wards"]] == [str(world.ward)]
    assert body["wards"][0]["sites"] == [
        {"code": "branch", "name": "分院"},
        {"code": "main", "name": "本部"},
    ]


def test_missing_invalid_revoked_and_expired_tokens_are_401(
    client: TestClient, world: World, owner: psycopg.Connection
) -> None:
    """AC-04."""
    assert_problem(Api(client, None).get("/me"), 401, "UNAUTHENTICATED")
    assert_problem(Api(client, "nst_bogus").get("/me"), 401, "UNAUTHENTICATED")
    revoked = admin.issue_token(owner, world.head_nurse)
    admin.revoke_token(owner, revoked)
    assert_problem(Api(client, revoked).get("/me"), 401, "UNAUTHENTICATED")
    expired = admin.issue_token(owner, world.head_nurse, datetime.now(UTC) - timedelta(seconds=1))
    assert_problem(Api(client, expired).get("/me"), 401, "UNAUTHENTICATED")


def test_inactive_user_is_401(client: TestClient, world: World, owner: psycopg.Connection):
    owner.execute("UPDATE app_user SET active = false WHERE id = %s", (world.head_nurse,))
    assert_problem(Api(client, world.head_token).get("/me"), 401, "UNAUTHENTICATED")


def test_foreign_sibling_and_missing_wards_are_403(head: Api, world: World) -> None:
    """AC-05: same answer whether the ward exists or not."""
    for ward in (world.sibling_ward, world.foreign_ward, "0190f5d6-0000-7000-8000-000000000000"):
        assert_problem(head.get(f"/wards/{ward}"), 403, "WARD_FORBIDDEN")
    assert head.get(f"/wards/{world.ward}").status_code == 200


def test_malformed_ward_id_is_422(head: Api) -> None:
    body = assert_problem(head.get("/wards/not-a-uuid"), 422, "VALIDATION_FAILED")
    assert body["errors"]


def test_nurse_can_read_but_not_write(nurse: Api, world: World) -> None:
    """AC-06."""
    assert nurse.get(f"/wards/{world.ward}/staff").status_code == 200
    resp = nurse.post(f"/wards/{world.ward}/staff", {"employee_no": "E1", "name": "x"})
    assert_problem(resp, 403, "ROLE_FORBIDDEN")


def test_identity_fields_in_body_are_rejected(head: Api, world: World) -> None:
    """AC-07."""
    resp = head.post(
        f"/wards/{world.ward}/staff",
        {"employee_no": "E1", "name": "x", "tenant_id": str(world.other_tenant)},
    )
    body = assert_problem(resp, 422, "VALIDATION_FAILED")
    assert any(e["path"].endswith("tenant_id") for e in body["errors"])


def test_unknown_route_is_problem_json(head: Api) -> None:
    assert_problem(head.get("/nope"), 404, "NOT_FOUND")


def test_unexpected_errors_are_500_without_internals(
    app: FastAPI, client: TestClient, world: World
) -> None:
    """AC-12."""

    @app.get("/api/v1/_boom")
    def boom() -> None:
        raise RuntimeError("secret internal detail")

    resp = Api(client, world.head_token).get("/_boom")
    body = assert_problem(resp, 500, "INTERNAL")
    assert "secret" not in resp.text
    assert body["detail"]
