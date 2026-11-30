"""Organization tree and nursing_dept specialist authorization routes (S27 AC-03, AC-05)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, NursingDeptScope, Principal, database
from nsched_api.db import Conn, Database
from nsched_api.domain.org import (
    grant_out,
    list_specialist_candidates,
    org_tree,
    verify_scope_in_tenant,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7

router = APIRouter(tags=["org"])


class ScopeGrantItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_level: Literal["tenant", "campus", "department", "ward"]
    scope_id: uuid.UUID
    access_mode: Literal["read", "write"] = "write"
    allow_cross_ward_copy: bool = False


class SpecialistGrantCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID
    scopes: list[ScopeGrantItem] = Field(min_length=1, max_length=50)


@router.get("/org/tree")
def get_org_tree(
    principal: CurrentPrincipal, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """Return the caller's readable organization subtree (campuses -> departments -> wards)."""
    with db.tx_for_principal(principal) as conn:
        return org_tree(conn, principal)


@router.get("/admin/specialist-candidates")
def get_specialist_candidates(
    scope: NursingDeptScope,
    db: Annotated[Database, Depends(database)],
    job_title: Annotated[str | None, Query(max_length=64)] = None,
    employee_no: Annotated[str | None, Query(max_length=64)] = None,
    campus_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    ward_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Search same-tenant candidate staff/users for scheduler specialist delegation."""
    with db.tx_for_scope(scope) as conn:
        return list_specialist_candidates(
            conn,
            scope.tenant_id,
            job_title=job_title,
            employee_no=employee_no,
            campus_id=campus_id,
            department_id=department_id,
            ward_id=ward_id,
        )


@router.get("/admin/specialist-grants")
def list_specialist_grants(
    scope: NursingDeptScope,
    db: Annotated[Database, Depends(database)],
    user_id: uuid.UUID | None = None,
    include_revoked: bool = False,
) -> list[dict[str, Any]]:
    """List organization scope grants within the current tenant."""
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            """
            SELECT
                s.id, s.user_id, s.scope_level, s.scope_id, s.access_mode,
                s.allow_cross_ward_copy, s.granted_by, s.granted_at, s.revoked_at,
                u.display_name AS user_display_name,
                u.role AS user_role,
                coalesce(u.employee_no, st.employee_no) AS employee_no,
                coalesce(u.job_title, st.job_title) AS job_title
            FROM user_org_scope s
            JOIN app_user u ON u.id = s.user_id AND u.tenant_id = s.tenant_id
            LEFT JOIN staff st ON st.id = u.staff_id AND st.tenant_id = u.tenant_id
            WHERE s.tenant_id = %s
              AND s.grant_kind = 'specialist_delegation'
              AND (%s::uuid IS NULL OR s.user_id = %s)
              AND (%s OR s.revoked_at IS NULL)
            ORDER BY s.granted_at DESC, s.id DESC
            """,
            (scope.tenant_id, user_id, user_id, include_revoked),
        ).fetchall()
    return [grant_out(r) for r in rows]


def _caller_covers_grant_scope(principal: Principal, scope_level: str, scope_id: uuid.UUID) -> bool:
    """Return True iff the caller holds active write authority covering (scope_level, scope_id)."""
    if scope_level == "tenant":
        return principal.has_tenant_write_scope and scope_id == principal.tenant_id
    if scope_level == "campus":
        return principal.has_tenant_write_scope or scope_id in principal.campus_data_write_ids
    if scope_level == "department":
        return principal.has_tenant_write_scope or scope_id in principal.department_data_write_ids
    if scope_level == "ward":
        return principal.has_tenant_write_scope or scope_id in principal.write_ward_ids
    return False


@router.post("/admin/specialist-grants", status_code=201)
def create_specialist_grants(
    request: Request,
    scope: NursingDeptScope,
    key: IdempotencyKey,
    body: SpecialistGrantCreate,
) -> JSONResponse:
    """Grant one or more org scopes to an active same-tenant user (promotes nurse to specialist)."""

    def _authorize_grant(_conn: Conn) -> None:
        for item in body.scopes:
            if not _caller_covers_grant_scope(scope.principal, item.scope_level, item.scope_id):
                raise ApiError(
                    403,
                    "ORG_SCOPE_FORBIDDEN",
                    "当前账号没有该组织范围的授权写权",
                    "局部护理部或无全院写权账号不可授予超出自身有效写权限范围的组织授权",
                )

    def operation(conn: Conn) -> tuple[int, Any]:
        target = conn.execute(
            "SELECT id, role FROM app_user WHERE id = %s AND tenant_id = %s AND active",
            (body.user_id, scope.tenant_id),
        ).fetchone()
        if target is None:
            raise ApiError(404, "USER_NOT_FOUND", "没有找到该同院有效用户")
        if target["role"] == "nursing_dept":
            raise ApiError(
                422,
                "INVALID_GRANT_TARGET",
                "不能对护理部账号授予排班专员权限",
                "护理部账号本身为租户级管理角色，不可作为排班专员授权目标",
            )

        seen_pairs: set[tuple[str, uuid.UUID]] = set()
        for idx, item in enumerate(body.scopes):
            pair = (item.scope_level, item.scope_id)
            if pair in seen_pairs:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "授权范围包含重复项",
                    errors=[{"path": f"scopes[{idx}]", "message": "重复的组织范围"}],
                )
            seen_pairs.add(pair)
            if not verify_scope_in_tenant(conn, scope.tenant_id, item.scope_level, item.scope_id):
                raise ApiError(
                    403,
                    "ORG_SCOPE_FORBIDDEN",
                    "组织范围不存在或不属于当前医院",
                    "不能授权跨院区租户或不存在的组织范围",
                )
            if not _caller_covers_grant_scope(scope.principal, item.scope_level, item.scope_id):
                raise ApiError(
                    403,
                    "ORG_SCOPE_FORBIDDEN",
                    "当前账号没有该组织范围的授权写权",
                    "局部护理部或无全院写权账号不可授予超出自身有效写权限范围的组织授权",
                )

        granted_rows: list[dict[str, Any]] = []
        for item in body.scopes:
            # Coexist cleanly with org_assignment: only look up/update specialist_delegation rows
            # so granting or later revoking a specialist delegation NEVER mutates org_assignment.
            existing = conn.execute(
                """
                SELECT id, grant_kind FROM user_org_scope
                WHERE tenant_id = %s AND user_id = %s
                  AND scope_level = %s AND scope_id = %s
                  AND grant_kind = 'specialist_delegation'
                  AND revoked_at IS NULL
                FOR UPDATE
                """,
                (scope.tenant_id, body.user_id, item.scope_level, item.scope_id),
            ).fetchone()
            if existing is not None:
                row = conn.execute(
                    """
                    UPDATE user_org_scope
                       SET access_mode = %s,
                           allow_cross_ward_copy = %s,
                           granted_by = %s,
                           granted_at = now()
                     WHERE id = %s AND tenant_id = %s
                    RETURNING id, user_id, scope_level, scope_id, access_mode,
                              allow_cross_ward_copy, granted_by, granted_at, revoked_at
                    """,
                    (
                        item.access_mode,
                        item.allow_cross_ward_copy,
                        scope.principal.user_id,
                        existing["id"],
                        scope.tenant_id,
                    ),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    INSERT INTO user_org_scope
                        (id, tenant_id, user_id, scope_level, scope_id,
                         access_mode, allow_cross_ward_copy, grant_kind, granted_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'specialist_delegation', %s)
                    RETURNING id, user_id, scope_level, scope_id, access_mode,
                              allow_cross_ward_copy, granted_by, granted_at, revoked_at
                    """,
                    (
                        uuid7(),
                        scope.tenant_id,
                        body.user_id,
                        item.scope_level,
                        item.scope_id,
                        item.access_mode,
                        item.allow_cross_ward_copy,
                        scope.principal.user_id,
                    ),
                ).fetchone()
            assert row is not None
            granted_rows.append(row)

        if target["role"] == "nurse":
            conn.execute("SELECT promote_specialist_role(%s)", (body.user_id,))

        updated = conn.execute(
            "SELECT role FROM app_user WHERE id = %s AND tenant_id = %s",
            (body.user_id, scope.tenant_id),
        ).fetchone()
        assert updated is not None
        role_after: str = updated["role"]

        audit.record(
            conn,
            request,
            scope,
            "specialist.grant",
            "user",
            str(body.user_id),
            {
                "role_after": role_after,
                "grant_ids": [str(g["id"]) for g in granted_rows],
                "scopes": [
                    {
                        "scope_level": g["scope_level"],
                        "scope_id": str(g["scope_id"]),
                        "access_mode": g["access_mode"],
                        "allow_cross_ward_copy": bool(g["allow_cross_ward_copy"]),
                    }
                    for g in granted_rows
                ],
            },
        )
        return 201, {
            "user_id": str(body.user_id),
            "role": role_after,
            "grants": [grant_out(g) for g in granted_rows],
        }

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_authorize_grant,
    )


@router.post("/admin/specialist-grants/{grant_id}/revoke")
def revoke_specialist_grant(
    request: Request,
    scope: NursingDeptScope,
    key: IdempotencyKey,
    grant_id: uuid.UUID,
) -> JSONResponse:
    """Soft-revoke a scope grant and auto-demote promoted nurse specialists with no grants left."""

    def _authorize_revoke(conn: Conn) -> None:
        existing = conn.execute(
            "SELECT scope_level, scope_id FROM user_org_scope "
            "WHERE id = %s AND tenant_id = %s AND grant_kind = 'specialist_delegation'",
            (grant_id, scope.tenant_id),
        ).fetchone()
        if existing is not None and not _caller_covers_grant_scope(
            scope.principal, existing["scope_level"], existing["scope_id"]
        ):
            raise ApiError(
                403,
                "ORG_SCOPE_FORBIDDEN",
                "当前账号没有撤销该组织范围授权的权限",
            )

    def operation(conn: Conn) -> tuple[int, Any]:
        row = conn.execute(
            """
            SELECT id, user_id, scope_level, scope_id, access_mode,
                   allow_cross_ward_copy, granted_by, granted_at, revoked_at
            FROM user_org_scope
            WHERE id = %s AND tenant_id = %s AND grant_kind = 'specialist_delegation'
            FOR UPDATE
            """,
            (grant_id, scope.tenant_id),
        ).fetchone()
        if row is None:
            raise ApiError(404, "GRANT_NOT_FOUND", "没有找到这条排班专员授权记录")
        if not _caller_covers_grant_scope(scope.principal, row["scope_level"], row["scope_id"]):
            raise ApiError(
                403,
                "ORG_SCOPE_FORBIDDEN",
                "当前账号没有撤销该组织范围授权的权限",
            )

        if row["revoked_at"] is None:
            updated_row = conn.execute(
                """
                UPDATE user_org_scope
                   SET revoked_at = now()
                 WHERE id = %s AND tenant_id = %s AND grant_kind = 'specialist_delegation'
                RETURNING id, user_id, scope_level, scope_id, access_mode,
                          allow_cross_ward_copy, granted_by, granted_at, revoked_at
                """,
                (grant_id, scope.tenant_id),
            ).fetchone()
            assert updated_row is not None
            row = updated_row

        demoted_row = conn.execute(
            "SELECT demote_specialist_if_no_grants(%s) AS demoted",
            (row["user_id"],),
        ).fetchone()
        demoted = bool(demoted_row["demoted"]) if demoted_row is not None else False

        user_row = conn.execute(
            "SELECT role FROM app_user WHERE id = %s AND tenant_id = %s",
            (row["user_id"], scope.tenant_id),
        ).fetchone()
        assert user_row is not None
        role_after: str = user_row["role"]

        audit.record(
            conn,
            request,
            scope,
            "specialist.revoke",
            "user_org_scope",
            str(grant_id),
            {
                "user_id": str(row["user_id"]),
                "scope_level": row["scope_level"],
                "scope_id": str(row["scope_id"]),
                "demoted": demoted,
                "role_after": role_after,
            },
        )
        return 200, {
            "id": str(row["id"]),
            "user_id": str(row["user_id"]),
            "revoked_at": row["revoked_at"].isoformat(),
            "demoted": demoted,
            "role": role_after,
        }

    return run_write(
        request,
        scope,
        key,
        {"grant_id": str(grant_id)},
        operation,
        authorize=_authorize_revoke,
    )
